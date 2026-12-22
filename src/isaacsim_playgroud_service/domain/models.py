"""isaacsim_playgroud_service 的 REST/WS 契约模型。"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


SCHEMA = "isaacsim-session/v1"

# ---------------------------------------------------------------------------
# 契约模型
# ---------------------------------------------------------------------------


class PoseModel(BaseModel):
    position: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0], min_length=3, max_length=3)
    orientation: list[float] = Field(default_factory=lambda: [1.0, 0.0, 0.0, 0.0], min_length=4, max_length=4)

    @field_validator("orientation")
    @classmethod
    def _check_quaternion(cls, value: list[float]) -> list[float]:
        norm = sum(v * v for v in value) ** 0.5
        if abs(norm - 1.0) > 1e-3:
            raise ValueError("orientation 必须是单位四元数 wxyz")
        return value


class GripperModel(BaseModel):
    kind: str = "panda_hand"
    prim_path: str = ""
    joint_names: list[str] = Field(default_factory=list)
    open: float = 0.04
    closed: float = 0.0


class RobotModel(BaseModel):
    id: str
    kind: str = "robot_arm"
    model: str = "franka"
    usd: str = ""
    prim_path: str = ""
    base_pose: PoseModel = Field(default_factory=PoseModel)
    gripper: GripperModel | None = None
    capabilities: list[str] = Field(default_factory=list)
    grasp_poses: dict[str, PoseModel] = Field(default_factory=dict)


class ObjectModel(BaseModel):
    id: str
    kind: str = "cube"
    usd: str = ""
    prim_path: str = ""
    size: float = 0.05
    mass: float = 0.05
    initial_pose: PoseModel = Field(default_factory=PoseModel)
    grasp_poses: dict[str, PoseModel] = Field(default_factory=dict)


class CameraModel(BaseModel):
    id: str
    kind: str = "camera"
    prim_path: str = ""
    position: list[float] = Field(default_factory=list)
    look_at: list[float] = Field(default_factory=list)
    resolution: list[int] = Field(default_factory=lambda: [640, 480])
    focal_length: float = 0.03
    enabled: bool = True


class SceneModel(BaseModel):
    ground_usd: str = ""
    scene_usd: str = ""
    physics_dt: float = 0.0167
    sim_device: str = "cpu"


class CommandModel(BaseModel):
    """场景控制命令（会话命令库条目 / 原子命令描述）。

    kind 支持命令目录中的全部原语（含别名）；仅 ``arm.move_joints`` 等新原语的
    专用参数放在 ``params`` 中，旧字段保持 v1 兼容。
    """

    id: str
    kind: str
    target: str = ""
    position: list[float] = Field(
        default_factory=lambda: [0.0, 0.0, 0.0], min_length=3, max_length=3
    )
    orientation: list[float] = Field(
        default_factory=lambda: [1.0, 0.0, 0.0, 0.0], min_length=4, max_length=4
    )
    height: float = Field(default=0.3, ge=0.0)
    duration: float = Field(default=1.0, ge=0.0)
    #: 夹爪开合比例（1=开，0=合），仅 set_gripper 使用。
    value: float = Field(default=1.0, ge=0.0, le=1.0)
    description: str = ""
    #: 新原语专用参数（如 joints / pose / frames / ids），平铺字段优先。
    params: dict[str, Any] = Field(default_factory=dict)
    timeout_s: float | None = Field(default=None, gt=0.0)

    @field_validator("orientation")
    @classmethod
    def _check_quaternion(cls, value: list[float]) -> list[float]:
        norm = sum(v * v for v in value) ** 0.5
        if abs(norm - 1.0) > 1e-3:
            raise ValueError("orientation 必须是单位四元数 wxyz")
        return value

    @field_validator("kind")
    @classmethod
    def _check_kind(cls, value: str) -> str:
        from .commands.catalog import CommandValidationError, resolve_spec

        kind = str(value or "").strip()
        try:
            resolve_spec(kind)
        except CommandValidationError as exc:
            raise ValueError(exc.message) from exc
        return kind


class SessionConfig(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    format: str = Field(default=SCHEMA, alias="schema")
    id: str
    name: str = ""
    engine: str = "isaac_sim"
    launch_mode: Literal["gui", "headless"] = "headless"
    scene: SceneModel = Field(default_factory=SceneModel)
    robots: list[RobotModel] = Field(default_factory=list)
    objects: list[ObjectModel] = Field(default_factory=list)
    cameras: list[CameraModel] = Field(default_factory=list)
    commands: list[CommandModel] = Field(default_factory=list)
    endpoints: dict[str, str] = Field(default_factory=dict)

    @field_validator("format")
    @classmethod
    def _check_format(cls, value: str) -> str:
        if value != SCHEMA:
            raise ValueError(f"不支持的 schema: {value}")
        return value


class AssetInfo(BaseModel):
    id: str
    kind: str
    usd: str = ""
    prim_path: str = ""
    position: list[float] = Field(default_factory=list)
    orientation: list[float] = Field(default_factory=list)
    capabilities: list[str] = Field(default_factory=list)
    metadata_json: str = "{}"
    # 以下字段仅在 include_live=true 且扩展回报过运行时状态时填充；旧调用方不受影响。
    loaded: bool | None = None
    prim_type: str = ""
    runtime_message: str = ""
    reported_at: float | None = None


class UsdBreadcrumb(BaseModel):
    name: str
    path: str


class UsdBrowseEntry(BaseModel):
    name: str
    path: str
    is_dir: bool
    usd: bool = False
    size: int = 0
    mtime: float = 0.0


class UsdBrowseResponse(BaseModel):
    path: str
    parent: str | None = None
    roots: list[str] = Field(default_factory=list)
    breadcrumbs: list[UsdBreadcrumb] = Field(default_factory=list)
    entries: list[UsdBrowseEntry] = Field(default_factory=list)


class BrowseTreeNode(BaseModel):
    """目录层级树节点（只读，供网页做层级选择）。"""

    name: str
    path: str
    is_dir: bool = True
    usd_count: int = 0
    children: list["BrowseTreeNode"] = Field(default_factory=list)
    truncated: bool = False


class BrowseTreeResponse(BaseModel):
    roots: list[str] = Field(default_factory=list)
    nodes: list[BrowseTreeNode] = Field(default_factory=list)
    max_depth: int = 3
    truncated: bool = False


class ConfigInfo(BaseModel):
    """本服务提供的可导入配置（节点类型 / 资源定义 YAML）。"""

    name: str
    kind: Literal["node_types", "robot_resources", "other"] = "other"
    description: str = ""
    sha256: str = ""
    size: int = 0
    path: str = ""


class ConfigListResponse(BaseModel):
    directory: str
    configs: list[ConfigInfo] = Field(default_factory=list)


class SessionListItem(BaseModel):
    """本服务可见的会话清单：不依赖共享磁盘，网页据此发现远端会话。"""

    id: str
    name: str = ""
    launch_mode: str = "headless"
    robots: int = 0
    objects: int = 0
    cameras: int = 0
    commands: int = 0
    live: bool = False


class LiveSessionInfo(BaseModel):
    """外部或本服务启动的 Isaac Sim 心跳租约。"""

    session_id: str
    pid: int | None = None
    host: str = ""
    mode: str = "external"
    started_at: float = 0.0
    last_seen: float = 0.0
    age_seconds: float = 0.0
    live: bool = True
    managed: bool = False
    cameras: list[str] = Field(default_factory=list)
    session_name: str = ""
    phase: str = "running"


class HeartbeatRequest(BaseModel):
    """Kit 扩展注册/续租；外部启动的会话可随心跳带上完整配置。"""

    session_id: str
    pid: int | None = None
    host: str = ""
    mode: Literal["managed", "external"] = "external"
    started_at: float | None = None
    cameras: list[str] = Field(default_factory=list)
    active: bool = True
    config: dict[str, Any] | None = None


class RuntimeAssetInfo(BaseModel):
    """Kit 扩展回报的单个资产运行时状态。"""

    id: str
    kind: str = ""
    prim_path: str = ""
    usd: str = ""
    loaded: bool = False
    prim_type: str = ""
    message: str = ""


class RuntimeAssetReport(BaseModel):
    session_id: str
    assets: list[RuntimeAssetInfo] = Field(default_factory=list)


class UsdPrimNode(BaseModel):
    """USD Prim 树节点（只读）。"""

    path: str
    name: str = ""
    type: str = ""
    children: list["UsdPrimNode"] = Field(default_factory=list)


class UsdTreeResponse(BaseModel):
    path: str
    root: UsdPrimNode
    prim_count: int = 0
    truncated: bool = False


class RuntimeStartRequest(BaseModel):
    session_id: str
    generated_dir: str = ""
    launch_mode: Literal["gui", "headless"] | None = None


class RuntimeStopRequest(BaseModel):
    session_id: str


class RuntimeCommandRequest(BaseModel):
    session_id: str
    command_id: str
    overrides: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = None


class RuntimeCommandDispatch(BaseModel):
    session_id: str
    command: dict[str, Any] | None = None
    #: 新协议字段：作业 ID 与超时；旧 Kit 只读 command 字段。
    job_id: str | None = None
    timeout_s: float | None = None


class ControlWorldRequest(BaseModel):
    """世界控制请求（REST/WS 统一词表）。"""

    command: Literal["load_scene", "pause", "resume", "step", "reset"]
    session_id: str
    frames: int = Field(default=0, ge=0)
    scene: str = ""
    expected_world_epoch: int = 0


class OperationStatus(BaseModel):
    session_id: str
    running: bool
    pid: int | None = None
    phase: str = "stopped"
    message: str = ""
    job_id: str = ""


class StatusInfo(BaseModel):
    """会话监测面：扩展是否在线、本服务是否派生进程。"""

    session_id: str
    playgroud_online: bool
    running: bool
    phase: str
    pid: int | None = None
    launch_mode: str = "headless"
    message: str = ""
    live: bool = False
    managed: bool = False


class FramePush(BaseModel):
    """Kit 扩展推送的一批 JPEG 帧（base64 编码，避免 multipart 依赖）。"""

    session_id: str
    frames: dict[str, str] = Field(default_factory=dict)


class PreviewSettingsRequest(BaseModel):
    """切换相机预览帧率（WebRTC 推流）：默认 30fps，最大 120fps。"""

    session_id: str
    fps: int = Field(ge=1, le=120)


class PreviewSettings(BaseModel):
    """会话当前的相机预览帧率设置及允许范围。"""

    session_id: str
    fps: int
    min_fps: int = 1
    max_fps: int = 120
    default_fps: int = 30


class ProcessLogModel(BaseModel):
    """Isaac Sim 子进程日志尾部；path 为空表示服务侧无可读文件。"""

    session_id: str
    path: str = ""
    lines: list[str] = Field(default_factory=list)
    truncated: bool = False
    message: str = ""


# ---------------------------------------------------------------------------
# 命令作业（原子命令生命周期）
# ---------------------------------------------------------------------------

JobStatus = Literal[
    "queued",
    "dispatching",
    "running",
    "canceling",
    "succeeded",
    "failed",
    "canceled",
    "timed_out",
]
TERMINAL_JOB_STATUSES: frozenset[str] = frozenset(
    {"succeeded", "failed", "canceled", "timed_out"}
)


class CommandSubmitRequest(BaseModel):
    """提交原子命令：引用会话命令库或内联命令，可覆盖参数。"""

    command_id: str | None = None
    command: dict[str, Any] | None = None
    overrides: dict[str, Any] = Field(default_factory=dict)
    timeout_s: float | None = Field(default=None, gt=0.0)
    idempotency_key: str | None = None
    source: dict[str, Any] = Field(default_factory=dict)
    #: 阻塞等待终态的毫秒数（0 表示立即返回）。
    wait_ms: int = Field(default=0, ge=0, le=600000)


class CommandJob(BaseModel):
    job_id: str
    session_id: str
    command_id: str = ""
    kind: str = ""
    target: str = ""
    status: JobStatus = "queued"
    queue_position: int | None = None
    command: dict[str, Any] = Field(default_factory=dict)
    source: dict[str, Any] = Field(default_factory=dict)
    delivery: str = ""
    submitted_at: float
    dispatched_at: float | None = None
    started_at: float | None = None
    finished_at: float | None = None
    timeout_s: float = 10.0
    progress: float = 0.0
    message: str = ""
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    attempts: int = 0


class CommandJobList(BaseModel):
    session_id: str
    items: list[CommandJob] = Field(default_factory=list)
    active_job_id: str | None = None


class CommandCancelResult(BaseModel):
    job_id: str
    status: str
    message: str = ""


class CommandReportRequest(BaseModel):
    """Kit 通过 HTTP 回报作业状态（WS 不可用时的回退通道）。"""

    event: Literal["accepted", "started", "progress", "completed", "failed", "canceled"]
    progress: float | None = Field(default=None, ge=0.0, le=1.0)
    message: str = ""
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# 结构化日志事件
# ---------------------------------------------------------------------------


class LogEvent(BaseModel):
    ts: str
    epoch_ms: int
    level: Literal["debug", "info", "warning", "error", "critical"] = "info"
    source: str = "service"
    session_id: str | None = None
    job_id: str | None = None
    task_run_id: str | None = None
    step_id: str | None = None
    logger: str = ""
    event: str = ""
    message: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    repeat_count: int = 1


class LogEventPage(BaseModel):
    items: list[LogEvent] = Field(default_factory=list)
    total: int = 0
    next_cursor: str | None = None


# ---------------------------------------------------------------------------
# 会话存储 + 进程表
# ---------------------------------------------------------------------------

UsdPrimNode.model_rebuild()
BrowseTreeNode.model_rebuild()
