"""任务定义（``isaacsim-task/v1``）与运行记录的数据模型。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TASK_SCHEMA = "isaacsim-task/v1"


class InputSpec(BaseModel):
    """任务输入参数声明；网页端与编排系统据此生成参数表单/校验。"""

    model_config = ConfigDict(extra="forbid")

    type: Literal["string", "number", "bool", "list", "object"] = "string"
    default: Any = None
    min: float | None = None
    max: float | None = None
    enum: list[Any] | None = None
    description: str = ""
    required: bool = False


class TaskSessionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    ensure_running: bool = False
    reset_before: bool = False
    startup_timeout_s: float = Field(default=60.0, gt=0.0)


class RetrySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=1, ge=1, le=5)
    backoff_s: float = Field(default=0.5, ge=0.0)
    on: list[Literal["failed", "timed_out", "canceled"]] = Field(
        default_factory=lambda: ["failed", "timed_out"]
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_yaml_on_key(cls, data: Any) -> Any:
        """YAML 1.1 会把未加引号的键 ``on`` 解析成布尔 True，这里还原。"""
        if isinstance(data, dict) and True in data and "on" not in data:
            normalized = dict(data)
            normalized["on"] = normalized.pop(True)
            return normalized
        return data


class WaitUntilSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: str
    op: Literal["eq", "ne", "gt", "ge", "lt", "le", "between", "near"] = "eq"
    value: Any = None
    tolerance: float = Field(default=0.01, gt=0.0)


class WaitForSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: dict[str, Any]
    until: WaitUntilSpec
    interval_s: float = Field(default=0.2, gt=0.0)
    timeout_s: float = Field(default=5.0, gt=0.0)


class AssertSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["pose_near", "field"] = "field"
    #: pose_near：目标物体 id
    target: str = ""
    #: 允许列表或占位符（如 "${inputs.target_pose}"），运行时替换后校验
    position: Any = None
    tolerance: float = Field(default=0.02, gt=0.0)
    #: field：先执行只读命令再比较字段
    command: dict[str, Any] | None = None
    field: str = ""
    op: Literal["eq", "ne", "gt", "ge", "lt", "le", "between", "near"] = "eq"
    value: Any = None
    message: str = ""


class ForEachSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    items: Any
    as_: str = Field(default="item", alias="as")
    steps: list["StepSpec"] = Field(default_factory=list)


class StepSpec(BaseModel):
    """任务步骤：引用命令/宏、延时、等待、断言或控制流块。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    id: str
    name: str = ""
    use: str | dict[str, Any] | None = None
    with_args: dict[str, Any] = Field(default_factory=dict, alias="with")
    inputs: dict[str, Any] = Field(default_factory=dict)
    when: str | bool | None = None
    timeout_s: float | None = Field(default=None, gt=0.0)
    retry: RetrySpec | None = None
    on_failure: str | dict[str, Any] = "fail"
    record: bool = True
    delay_s: float | None = Field(default=None, ge=0.0)
    wait_for: WaitForSpec | None = None
    assert_spec: AssertSpec | None = Field(default=None, alias="assert")
    steps: list["StepSpec"] | None = None
    parallel: list["StepSpec"] | None = None
    for_each: ForEachSpec | None = None

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        text = str(value or "").strip()
        if not text or any(ch.isspace() for ch in text):
            raise ValueError("步骤 id 不能为空且不能包含空白")
        return text


class MacroParamSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    required: bool = False
    default: Any = None
    description: str = ""


class MacroSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    params: dict[str, MacroParamSpec] = Field(default_factory=dict)
    steps: list[StepSpec] = Field(default_factory=list)


class VerifySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    command: dict[str, Any]
    until: WaitUntilSpec

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        text = str(value or "").strip()
        if not text:
            raise ValueError("verify.id 不能为空")
        return text


class TaskDefinition(BaseModel):
    """``tasks/**/*.yaml`` 的根模型。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_name: str = Field(alias="schema")
    id: str
    name: str = ""
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    version: int | str = 1
    session: TaskSessionSpec
    inputs: dict[str, InputSpec] = Field(default_factory=dict)
    vars: dict[str, Any] = Field(default_factory=dict)
    commands: dict[str, dict[str, Any]] = Field(default_factory=dict)
    macros: dict[str, MacroSpec] = Field(default_factory=dict)
    steps: list[StepSpec] = Field(default_factory=list)
    verify: list[VerifySpec] = Field(default_factory=list)
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    timeout_s: float = Field(default=120.0, gt=0.0)
    fail_on_verify: bool = True
    on_failure: Literal["fail", "continue_verify"] = "fail"

    @field_validator("schema_name")
    @classmethod
    def _check_schema(cls, value: str) -> str:
        if value != TASK_SCHEMA:
            raise ValueError(f"不支持的任务 schema: {value}（需要 {TASK_SCHEMA}）")
        return value

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        text = str(value or "").strip()
        if not text or any(ch.isspace() for ch in text):
            raise ValueError("任务 id 不能为空且不能包含空白")
        return text


StepSpec.model_rebuild()
ForEachSpec.model_rebuild()

RunStatus = Literal[
    "queued", "running", "succeeded", "failed", "canceled", "timed_out"
]
StepStatus = Literal[
    "pending", "running", "succeeded", "failed", "skipped", "canceled", "timed_out"
]


class TaskStepState(BaseModel):
    id: str
    name: str = ""
    type: str = ""
    kind: str = ""
    ref: str = ""
    status: StepStatus = "pending"
    command_job_id: str | None = None
    started_at: float | None = None
    finished_at: float | None = None
    attempts: int = 0
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    children: list[str] = Field(default_factory=list)


class TaskRun(BaseModel):
    run_id: str
    task_id: str
    task_name: str = ""
    session_id: str
    inputs: dict[str, Any] = Field(default_factory=dict)
    status: RunStatus = "queued"
    created_at: float
    started_at: float | None = None
    finished_at: float | None = None
    current_step_id: str | None = None
    progress: float = 0.0
    steps: list[TaskStepState] = Field(default_factory=list)
    verify_results: list[dict[str, Any]] = Field(default_factory=list)
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    outputs: dict[str, Any] = Field(default_factory=dict)
    error: dict[str, Any] | None = None
    source: dict[str, Any] = Field(default_factory=dict)
    #: 展开宏后的执行计划（dry-run 与任务详情预览用）。
    plan: list[dict[str, Any]] | None = None


class TaskSummary(BaseModel):
    id: str
    name: str = ""
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    version: int | str = 1
    session: str = ""
    inputs: dict[str, Any] = Field(default_factory=dict)
    file: str = ""
    valid: bool = True
    errors: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[dict[str, Any]] = Field(default_factory=list)


class TaskListResponse(BaseModel):
    directory: str
    tasks: list[TaskSummary] = Field(default_factory=list)


class TaskRunRequest(BaseModel):
    session_id: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    dry_run: bool = False
    wait: bool = False
    #: wait=true 时阻塞等待终态的最长秒数。
    timeout: float | None = Field(default=None, gt=0.0)
    #: 从指定步骤重跑（复用原运行已完成的步骤结果；仅 retry 接口使用）。
    from_step: str | None = None
    source: dict[str, Any] = Field(default_factory=dict)


class TaskRetryRequest(BaseModel):
    from_step: str | None = None
    wait: bool = False
    timeout: float | None = Field(default=None, gt=0.0)


class TaskValidateRequest(BaseModel):
    task_yaml: str | None = None
    task_id: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    session_id: str | None = None
