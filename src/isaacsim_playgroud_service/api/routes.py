"""REST 路由：会话/资产/USD/配置/生命周期/控制/命令作业/日志查询。"""
from __future__ import annotations

import base64
import platform
import time
from collections import deque
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response

from ..config import SCHEMA, isaac_root, isaacsim_version, service_version
from ..domain.commands import command_service
from ..domain.integrations.service import integration_service
from ..domain.event_log import query_events
from ..domain.events import bus
from ..domain.models import (
    TERMINAL_JOB_STATUSES, BrowseTreeResponse, CommandCancelResult, CommandJob,
    CommandJobList, CommandReportRequest, CommandSubmitRequest, ConfigListResponse,
    ConfigInfo, HeartbeatRequest, LiveSessionInfo, LogEventPage, OperationStatus,
    PreviewSettings, PreviewSettingsRequest, ProcessLogModel, RuntimeAssetInfo,
    RuntimeAssetReport, RuntimeCommandDispatch, RuntimeCommandRequest,
    RuntimeStartRequest, RuntimeStopRequest, SessionConfig, SessionListItem,
    StatusInfo, UsdBrowseResponse, UsdPrimNode, UsdTreeResponse, FramePush,
    ControlWorldRequest, AssetInfo,
)
from ..domain.store import (
    _browse_directory, _browse_tree, _config_infos, _resolve_browse_path,
    _LiveLease, _process_log_path, _resolve_config_file, _resolve_usd_file, _write_log_marker,
    frames, state,
)
from ..domain.tasks import task_loader, task_runner
from ..domain.tasks.models import (
    TaskListResponse, TaskRetryRequest, TaskRun, TaskRunRequest, TaskValidateRequest,
)
from ..domain.lifecycle import _PHASE_BY_COMMAND, _launch_runtime, terminate_process
from ..domain.usd_tree import parse_usd_tree
from ..domain import preview
from ..domain.webrtc import mediamtx

router = APIRouter()


def _submit_world_command(session_id: str, command: str, *, frames: int = 0, scene: str = "",
                          require_online: bool = True) -> CommandJob:
    kind = f"world.{command}"
    params: dict = {}
    if command == "step":
        params["frames"] = max(1, int(frames or 1))
    if command == "load_scene" and scene:
        params["scene_usd"] = scene
    if command == "reset" and scene:
        params["scene"] = scene
    return command_service.submit(
        session_id,
        command={"kind": kind, "params": params},
        source={"client": "world.control"},
        require_online=require_online,
    )

@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "schema": SCHEMA}


@router.get("/system/info")
def system_info() -> dict[str, Any]:
    """全局状态栏展示的版本/运行环境信息：服务版本、Python、Isaac Sim 安装版本与路径。"""
    return {
        "service_name": "isaacsim-playgroud-service",
        "service_version": service_version(),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "isaacsim_version": isaacsim_version() or None,
        "isaacsim_root": isaac_root(),
    }


@router.get("/status", response_model=StatusInfo)
def status(session_id: str) -> StatusInfo:
    """监测扩展是否在线：本服务派生的进程或外部会话心跳均可判定在线。"""
    cfg = state.get(session_id)
    rt = state.runtime(session_id)
    running, pid, phase, _message, managed, lease_live = state.runtime_view(session_id)
    online = running and ((managed and "isaacsim.playgroud" in rt.command) or lease_live)
    return StatusInfo(
        session_id=session_id,
        playgroud_online=online,
        running=running,
        phase=phase,
        pid=pid,
        launch_mode=rt.launch_mode or cfg.launch_mode,
        message="isaacsim_playgroud_service",
        live=lease_live,
        managed=managed,
    )


@router.post("/runtime/heartbeat", status_code=204)
def heartbeat(req: HeartbeatRequest) -> None:
    """Kit 扩展注册/续租：手动启动或异机启动的 Isaac Sim 也能被自动检测到。

    会话配置可随首次心跳上报；这样编排系统无需共享磁盘即可拉取该会话。
    """
    if not req.session_id or "/" in req.session_id or "\\" in req.session_id:
        raise HTTPException(status_code=400, detail=f"非法会话 ID: {req.session_id}")
    if req.config is not None:
        try:
            cfg = SessionConfig.model_validate(req.config)
        except Exception as exc:  # noqa: BLE001 - 配置非法时给出明确 422
            raise HTTPException(status_code=422, detail=f"心跳携带的会话配置无效: {exc}") from exc
        if cfg.id != req.session_id:
            raise HTTPException(status_code=400, detail="心跳会话 ID 与配置 ID 不一致")
        state.put(cfg)
    if not req.active:
        state.drop_live(req.session_id)
        bus.publish("live", {"session_id": req.session_id, "live": False})
        return
    now = time.time()
    lease = _LiveLease(
        session_id=req.session_id,
        pid=req.pid,
        host=req.host,
        mode=req.mode,
        started_at=req.started_at or now,
        last_seen=now,
        cameras=list(req.cameras),
    )
    state.touch_live(lease)


@router.delete("/runtime/heartbeat", status_code=204)
def heartbeat_off(session_id: str) -> None:
    """显式注销心跳（扩展 shutdown 时调用；网络失败也不影响仿真退出）。"""
    state.drop_live(session_id)


@router.get("/live/sessions", response_model=list[LiveSessionInfo])
def live_sessions() -> list[LiveSessionInfo]:
    """当前 live 会话：由心跳租约决定，过期自动剔除。"""
    return state.live_sessions()


@router.post("/frames", status_code=204)
def push_frames(req: FramePush) -> None:
    """Kit 扩展推帧；只接受已知会话，单帧上限 4 MB。"""
    state.get(req.session_id)
    for camera, encoded in req.frames.items():
        if not camera or "/" in camera or "\\" in camera:
            raise HTTPException(status_code=400, detail=f"非法相机名: {camera}")
        try:
            jpeg = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=f"相机 {camera} 的帧不是合法 base64") from exc
        if len(jpeg) > 4 * 1024 * 1024:
            raise HTTPException(status_code=413, detail=f"相机 {camera} 的帧过大")
        frames.put(req.session_id, camera, jpeg)
    bus.publish("frames", {"session_id": req.session_id, "cameras": list(req.frames)})


@router.get("/frames")
def list_frames(session_id: str) -> dict[str, object]:
    """列出会话相机、当前可用的预览方式与 WebRTC 播放信息。"""
    cfg = state.get(session_id)
    configured = {camera.id for camera in cfg.cameras if camera.enabled}
    lease = state.live_lease(session_id)
    live_cameras = set(lease.cameras) if lease is not None else set()
    cameras = sorted(configured | set(frames.cameras(session_id)) | live_cameras)
    return {
        "session_id": session_id,
        "cameras": cameras,
        "webrtc": mediamtx.describe(session_id=session_id, cameras=cameras),
        "preview": preview.describe(session_id),
    }


@router.get("/preview", response_model=PreviewSettings)
async def get_preview_settings(session_id: str) -> PreviewSettings:
    """查询会话当前的相机预览帧率（默认 30fps）。"""
    state.get(session_id)
    return PreviewSettings(**preview.describe(session_id))


@router.put("/preview", response_model=PreviewSettings)
async def put_preview_settings(req: PreviewSettingsRequest) -> PreviewSettings:
    """切换会话的 WebRTC 推流帧率（1..120fps），并通过事件总线通知 Kit 扩展立即生效。"""
    state.get(req.session_id)
    fps = preview.set_fps(req.session_id, req.fps)
    bus.publish("preview", {"session_id": req.session_id, "fps": fps})
    return PreviewSettings(**preview.describe(req.session_id))


@router.get("/frames/{camera}")
def get_frame(camera: str, session_id: str) -> Response:
    """返回最新一帧 JPEG；无帧时 404，让网页端显示占位。"""
    state.get(session_id)
    jpeg = frames.get(session_id, camera)
    if jpeg is None:
        raise HTTPException(status_code=404, detail=f"暂无相机帧: {camera}")
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/logs", response_model=ProcessLogModel)
def process_logs(session_id: str, lines: int = 200) -> ProcessLogModel:
    """返回 Isaac Sim 子进程日志尾部；lines 限 1..2000，避免前端一次拉爆。"""
    state.get(session_id)
    limit = max(1, min(lines, 2000))
    path = _process_log_path(session_id)
    if not path.exists():
        return ProcessLogModel(session_id=session_id, path="", lines=[])
    tail: deque[str] = deque(maxlen=limit)
    total = 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                total += 1
                tail.append(line)
    except OSError as exc:
        return ProcessLogModel(session_id=session_id, path="", message=f"日志读取失败: {exc}")
    return ProcessLogModel(
        session_id=session_id,
        path=str(path),
        lines=[line.rstrip("\r\n") for line in tail],
        truncated=total > limit,
    )


@router.get("/assets", response_model=list[AssetInfo])
def list_assets(session_id: str, include_live: bool = False) -> list[AssetInfo]:
    return state.assets(session_id, include_live=include_live)


@router.get("/browse", response_model=UsdBrowseResponse)
def browse_usd(path: str = "") -> UsdBrowseResponse:
    """浏览白名单目录，仅返回子目录与 USD 文件，供网页选择自定义 USD。"""
    target, roots = _resolve_browse_path(path)
    return _browse_directory(target, roots)


@router.get("/browse/tree", response_model=BrowseTreeResponse)
def browse_tree(path: str = "", max_depth: int = 3, max_entries: int = 80) -> BrowseTreeResponse:
    """目录层级树（只读），供网页做层级选择。"""
    return _browse_tree(path, max_depth, max_entries)


@router.get("/usd/tree", response_model=UsdTreeResponse)
def usd_tree(path: str = "") -> UsdTreeResponse:
    """只读解析 USD Prim 树，供网页按树结构绑定机械臂/夹爪/相机/物体。"""
    target = _resolve_usd_file(path)
    try:
        payload = parse_usd_tree(target)
    except Exception as exc:  # noqa: BLE001 - 解析失败统一映射 503 并带原因
        raise HTTPException(status_code=503, detail=f"USD 解析失败: {exc}") from exc
    return UsdTreeResponse(
        path=str(target),
        root=UsdPrimNode.model_validate(payload["root"]),
        prim_count=int(payload.get("prim_count", 0)),
        truncated=bool(payload.get("truncated", False)),
    )


@router.get("/configs", response_model=ConfigListResponse)
def list_configs() -> ConfigListResponse:
    """列出可导入编排系统的节点类型 / 资源定义 YAML。"""
    return _config_infos()


@router.get("/configs/{name}")
def get_config(name: str) -> Response:
    """读取单个 YAML 配置原文；文件名白名单校验，越界返回 403。"""
    path = _resolve_config_file(name)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"配置读取失败: {exc}") from exc
    return Response(content=text, media_type="application/yaml")


@router.post("/runtime/assets", status_code=204)
def report_runtime_assets(report: RuntimeAssetReport) -> None:
    """Kit 扩展回报实际装配结果；覆盖式存储，仅接受已知会话。"""
    state.get(report.session_id)
    rt = state.runtime(report.session_id)
    with state._lock:
        rt.live_assets = [asset.model_dump() for asset in report.assets]
        rt.assets_reported_at = time.time()


@router.get("/runtime/assets", response_model=RuntimeAssetReport)
def get_runtime_assets(session_id: str) -> RuntimeAssetReport:
    state.get(session_id)
    rt = state.runtime(session_id)
    return RuntimeAssetReport(
        session_id=session_id,
        assets=[RuntimeAssetInfo.model_validate(item) for item in rt.live_assets],
    )


@router.get("/sessions", response_model=list[SessionListItem])
def list_sessions() -> list[SessionListItem]:
    """列出本服务可见的会话；网页据此发现远端主机上的会话，不依赖共享磁盘。"""
    state.reload_sessions()
    result: list[SessionListItem] = []
    for session_id, cfg in sorted(state.sessions.items()):
        lease = state.live_lease(session_id)
        result.append(
            SessionListItem(
                id=session_id,
                name=cfg.name,
                launch_mode=cfg.launch_mode,
                robots=len(cfg.robots),
                objects=len(cfg.objects),
                cameras=len(cfg.cameras),
                commands=len(cfg.commands),
                live=lease is not None or state.runtime_view(session_id)[0],
            )
        )
    for lease in state.live_sessions():
        if any(item.id == lease.session_id for item in result):
            continue
        result.append(
            SessionListItem(
                id=lease.session_id,
                name=lease.session_name,
                launch_mode="headless",
                cameras=len(lease.cameras),
                live=True,
            )
        )
    return result


@router.get("/sessions/{session_id}", response_model=SessionConfig)
def get_session(session_id: str) -> SessionConfig:
    return state.get(session_id)


@router.put("/config", response_model=SessionConfig)
def put_config(cfg: SessionConfig) -> SessionConfig:
    state.put(cfg)
    bus.publish("status", {"session_id": cfg.id, "action": "config_saved"})
    return cfg


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session(session_id: str) -> None:
    state.delete(session_id)
    preview.clear(session_id)
    bus.publish("status", {"session_id": session_id, "action": "deleted"})


@router.post("/runtime/start", response_model=OperationStatus)
def runtime_start(req: RuntimeStartRequest) -> OperationStatus:
    cfg = state.get(req.session_id)
    command_service.on_session_restart(req.session_id, "session_restarted")
    result = _launch_runtime(
        cfg, req.session_id, req.generated_dir, launch_mode=req.launch_mode
    )
    bus.publish("status", {"session_id": req.session_id, "action": "start", "phase": result.phase})
    return result


@router.post("/runtime/reload", response_model=OperationStatus)
def runtime_reload(req: RuntimeStartRequest) -> OperationStatus:
    """重新加载会话：停掉当前进程并按最新磁盘配置重新拉起（USD/绑定/相机生效）。"""
    cfg = state.get(req.session_id)
    command_service.on_session_restart(req.session_id, "session_reloaded")
    rt = state.runtime(req.session_id)
    with state._lock:
        proc = rt.process
        if proc is not None and proc.poll() is None:
            terminate_process(proc)
        rt.process = None
        rt.phase = "stopped"
        rt.message = ""
        rt.launch_mode = ""
        _write_log_marker(rt.log_path or _process_log_path(req.session_id), "reload")
    return _launch_runtime(cfg, req.session_id, req.generated_dir, launch_mode=req.launch_mode)


@router.post("/runtime/stop", response_model=OperationStatus)
def runtime_stop(req: RuntimeStopRequest) -> OperationStatus:
    command_service.on_session_restart(req.session_id, "session_stopped")
    rt = state.runtime(req.session_id)
    with state._lock:
        proc = rt.process
        if proc is None or proc.poll() is not None:
            rt.phase = "stopped"
            return OperationStatus(session_id=req.session_id, running=False, pid=None, phase=rt.phase, message="未在运行")
        terminate_process(proc)
        rt.process = None
        rt.phase = "stopped"
        rt.message = ""
        rt.launch_mode = ""
        _write_log_marker(rt.log_path or _process_log_path(req.session_id), "stop")
        return OperationStatus(session_id=req.session_id, running=False, pid=None, phase=rt.phase, message="已停止")


@router.get("/runtime/status", response_model=OperationStatus)
def runtime_status(session_id: str) -> OperationStatus:
    running, pid, phase, message, _managed, _lease_live = state.runtime_view(session_id)
    return OperationStatus(session_id=session_id, running=running, pid=pid, phase=phase, message=message)


@router.post("/runtime/command", response_model=OperationStatus)
def queue_runtime_command(req: RuntimeCommandRequest) -> OperationStatus:
    """兼容旧入口：把会话命令库中的命令提交为命令作业并排入队列。"""
    job = command_service.submit(
        req.session_id,
        command_id=req.command_id,
        overrides=req.overrides,
        idempotency_key=req.idempotency_key,
        source={"client": "runtime_command"},
    )
    _running, pid, phase, _message, _managed, _lease_live = state.runtime_view(req.session_id)
    return OperationStatus(
        session_id=req.session_id,
        running=True,
        pid=pid,
        phase=phase,
        message=f"queued:{req.command_id}",
        job_id=job.job_id,
    )


@router.get("/runtime/command", response_model=RuntimeCommandDispatch)
def next_runtime_command(session_id: str) -> RuntimeCommandDispatch:
    """Kit 扩展轮询入口（回退通道）：取出下一条待执行作业。"""
    state.get(session_id)
    job = command_service.poll_next(session_id)
    if job is None:
        return RuntimeCommandDispatch(session_id=session_id)
    return RuntimeCommandDispatch(
        session_id=session_id,
        command=job.command,
        job_id=job.job_id,
        timeout_s=job.timeout_s,
    )


@router.post("/isaacsim/control_world", response_model=OperationStatus)
def control_world(req: ControlWorldRequest) -> OperationStatus:
    """世界控制 REST 入口：转为 world.* 原子命令并经作业队列下发 Kit。"""
    state.get(req.session_id)  # 未知会话直接 404
    running, pid, _phase, _message, _managed, _lease_live = state.runtime_view(req.session_id)
    if not running:
        raise HTTPException(status_code=409, detail="仿真器未运行，无法执行世界控制")
    job = _submit_world_command(
        req.session_id, req.command, frames=req.frames, scene=req.scene, require_online=False
    )
    rt = state.runtime(req.session_id)
    with state._lock:
        rt.phase = _PHASE_BY_COMMAND[req.command]
        rt.message = f"{req.command}(frames={req.frames})" if req.command == "step" else req.command
        bus.publish("status", {"session_id": req.session_id, "phase": rt.phase, "command": req.command})
        return OperationStatus(
            session_id=req.session_id,
            running=True,
            pid=pid,
            phase=rt.phase,
            message=rt.message,
            job_id=job.job_id,
        )


# ---------------------------------------------------------------------------
# 命令作业（原子命令）
# ---------------------------------------------------------------------------


@router.post("/sessions/{session_id}/commands", response_model=CommandJob)
def submit_session_command(session_id: str, req: CommandSubmitRequest) -> CommandJob:
    job = command_service.submit(
        session_id,
        command_id=req.command_id,
        command=req.command,
        overrides=req.overrides,
        timeout_s=req.timeout_s,
        idempotency_key=req.idempotency_key,
        source={**req.source, "client": req.source.get("client", "api")},
    )
    if req.wait_ms > 0:
        job = command_service.wait_job(job.job_id, timeout=req.wait_ms / 1000.0)
    return job


@router.get("/sessions/{session_id}/commands/jobs", response_model=list[CommandJob])
def list_session_command_jobs(
    session_id: str, status: str | None = None, limit: int = Query(default=100, ge=1, le=500)
) -> list[CommandJob]:
    state.get(session_id)
    return command_service.list_jobs(session_id, status=status, limit=limit)


@router.get("/sessions/{session_id}/commands/queue", response_model=CommandJobList)
def session_command_queue(session_id: str) -> CommandJobList:
    state.get(session_id)
    return command_service.queue_view(session_id)


@router.get("/sessions/{session_id}/commands/library")
def session_command_library_view(session_id: str) -> dict[str, object]:
    return command_service.library(session_id)


@router.get("/commands/catalog")
def commands_catalog() -> dict[str, object]:
    # 以 YAML 权威目录为底，叠加集成中心里网页可编辑的展示/文档字段。
    return integration_service.catalog_with_overrides()


@router.get("/commands/jobs/{job_id}", response_model=CommandJob)
def get_command_job(job_id: str) -> CommandJob:
    return command_service.get_job(job_id)


@router.post("/commands/jobs/{job_id}/cancel", response_model=CommandCancelResult)
def cancel_command_job(job_id: str) -> CommandCancelResult:
    job = command_service.cancel(job_id)
    return CommandCancelResult(job_id=job.job_id, status=job.status, message=job.message)


@router.post("/commands/jobs/{job_id}/report", response_model=CommandJob)
def report_command_job(job_id: str, req: CommandReportRequest) -> CommandJob:
    """Kit 通过 HTTP 回报作业状态（WS 不可用时的回退通道）。"""
    return command_service.report_request(job_id, req)


# ---------------------------------------------------------------------------
# 任务（tasks/*.yaml）与任务运行
# ---------------------------------------------------------------------------


@router.get("/tasks", response_model=TaskListResponse)
def list_tasks() -> TaskListResponse:
    return task_loader.list_tasks()


@router.get("/tasks/{task_id}")
def get_task(task_id: str) -> dict[str, Any]:
    loaded, summary = task_loader.get(task_id)
    defn = loaded.definition
    plan: list[dict[str, Any]] = []
    evaluation: dict[str, Any] | None = None
    if defn is not None:
        evaluation = task_loader.evaluate(defn, session_id=defn.session.id)
        plan = evaluation["plan"]
    return {
        "task": summary.model_dump(),
        "yaml": loaded.raw_text,
        "definition": defn.model_dump(by_alias=True) if defn is not None else None,
        "plan": plan,
        "errors": summary.errors,
        "warnings": summary.warnings,
        "inputs": evaluation["inputs"] if evaluation else {},
    }


@router.post("/tasks/validate")
def validate_task_route(req: TaskValidateRequest) -> dict[str, Any]:
    inputs = req.inputs if req.inputs else None
    if req.task_yaml is not None:
        return task_loader.validate_yaml(
            req.task_yaml, inputs=inputs, session_id=req.session_id
        )
    if not req.task_id:
        raise HTTPException(status_code=422, detail="需要 task_yaml 或 task_id")
    found = task_loader.find(req.task_id)
    if found is None:
        raise HTTPException(status_code=404, detail=f"未知任务: {req.task_id}")
    loaded, _summary = found
    defn = loaded.definition
    if defn is None:
        return {
            "valid": False,
            "errors": loaded.schema_errors,
            "warnings": [],
            "inputs": {},
            "plan": [],
        }
    return task_loader.evaluate(defn, inputs=inputs, session_id=req.session_id)


@router.post("/tasks/{task_id}/run", response_model=TaskRun)
def run_task(task_id: str, req: TaskRunRequest | None = None) -> TaskRun:
    request = req or TaskRunRequest()
    run = task_runner.start(task_id, request)
    if request.wait:
        run = task_runner.wait_run(run.run_id, timeout=request.timeout)
    return run


@router.get("/tasks/{task_id}/runs", response_model=list[TaskRun])
def list_task_runs(task_id: str, limit: int = Query(default=50, ge=1, le=500)) -> list[TaskRun]:
    return task_runner.list_runs(task_id=task_id, limit=limit)


@router.get("/task-runs/{run_id}", response_model=TaskRun)
def get_task_run(run_id: str) -> TaskRun:
    return task_runner.get_run(run_id)


@router.post("/task-runs/{run_id}/cancel", response_model=TaskRun)
def cancel_task_run(run_id: str) -> TaskRun:
    return task_runner.cancel(run_id)


@router.post("/task-runs/{run_id}/retry", response_model=TaskRun)
def retry_task_run(run_id: str, req: TaskRetryRequest | None = None) -> TaskRun:
    request = req or TaskRetryRequest()
    return task_runner.retry(
        run_id, from_step=request.from_step, wait=request.wait, timeout=request.timeout
    )


@router.get("/task-runs/{run_id}/logs", response_model=LogEventPage)
def task_run_logs(
    run_id: str,
    limit: int = Query(default=200, ge=1, le=1000),
    order: str = "asc",
) -> LogEventPage:
    task_runner.get_run(run_id)
    return query_events(task_run_id=run_id, limit=limit, order=order)


# ---------------------------------------------------------------------------
# 编排系统统一入口：一个端点同时承接命令作业与任务运行（同步语义）
# ---------------------------------------------------------------------------

_ORCH_CONTROL_KEYS = frozenset(
    {
        "session_id", "task_id", "command_id", "kind", "command", "inputs", "params",
        "overrides", "timeout", "timeout_s", "wait", "dry_run", "idempotency_key",
        "source", "from_step", "require_online", "task",
    }
)
_ORCH_IGNORED_PARAMS = frozenset(
    {"session_id", "task_id", "command_id", "kind", "wait", "timeout", "dry_run", "source"}
)


def _orchestrator_job_response(
    job: CommandJob, *, waited: bool, wait_timeout: float | None = None
) -> dict[str, Any]:
    terminal = job.status in TERMINAL_JOB_STATUSES
    success = job.status == "succeeded"
    error = job.error or {}
    base: dict[str, Any] = {
        "mode": "command",
        "job_id": job.job_id,
        "session_id": job.session_id,
        "kind": job.kind,
        "command_id": job.command_id,
        "status": job.status,
        "progress": job.progress,
        "result": job.result,
        "data": job.result,
        "error": job.error,
        "job": job.model_dump(),
    }
    if not terminal:
        base.update(
            {
                "success": False,
                "accepted": True,
                "message": (
                    f"等待执行结果超时（{wait_timeout:g}s），命令仍在执行"
                    if waited and wait_timeout
                    else "命令已接收"
                ),
                "error_code": "execute_timeout" if waited else None,
            }
        )
        return base
    base.update(
        {
            "success": success,
            "accepted": True,
            "message": "执行完成" if success else str(error.get("message") or job.message or job.status),
            "error_code": None if success else str(error.get("code") or job.status),
        }
    )
    return base


def _orchestrator_task_response(
    run: TaskRun, *, waited: bool, wait_timeout: float | None = None
) -> dict[str, Any]:
    terminal = run.status in {"succeeded", "failed", "canceled", "timed_out"}
    success = run.status == "succeeded"
    error = run.error or {}
    base: dict[str, Any] = {
        "mode": "task",
        "task_run_id": run.run_id,
        "run_id": run.run_id,
        "task_id": run.task_id,
        "session_id": run.session_id,
        "status": run.status,
        "progress": run.progress,
        "result": run.outputs,
        "outputs": run.outputs,
        "artifacts": run.artifacts,
        "verify": run.verify_results,
        "error": run.error,
        "run": run.model_dump(),
    }
    if not terminal:
        base.update(
            {
                "success": False,
                "accepted": True,
                "message": (
                    f"等待任务完成超时（{wait_timeout:g}s），任务仍在运行"
                    if waited and wait_timeout
                    else "任务已提交"
                ),
                "error_code": "execute_timeout" if waited else None,
            }
        )
        return base
    base.update(
        {
            "success": success,
            "accepted": True,
            "message": (
                f"任务完成：{run.task_name}"
                if success
                else str(error.get("message") or f"任务{run.status}")
            ),
            "error_code": None if success else str(error.get("code") or run.status),
        }
    )
    return base


@router.post("/orchestrator/execute")
def orchestrator_execute(payload: dict[str, Any]) -> dict[str, Any]:
    """编排系统统一执行入口：既支持任务节点（task_id）也支持原子命令/命令库引用。

    兼容两种载荷：
    - 扁平载荷（资源化 REST）：``{session_id, command_id|kind|task_id, ...}``；
    - 普通 RESTful 节点：``{inputs: {...}, params: {...}}``。
    默认同步等待终态并返回 ``{success, message, status, job_id|task_run_id, result, error}``。
    """
    data = dict(payload or {})
    inputs_block = data.get("inputs") if isinstance(data.get("inputs"), dict) else {}
    params_block = data.get("params") if isinstance(data.get("params"), dict) else {}
    session_id = str(
        data.get("session_id")
        or params_block.get("session_id")
        or inputs_block.get("session_id")
        or ""
    ).strip()
    task_id = str(
        data.get("task_id")
        or params_block.get("task_id")
        or inputs_block.get("task_id")
        or ""
    ).strip()
    wait_raw = data.get("wait")
    if wait_raw is None:
        wait_raw = params_block.get("wait", True)
    wait = bool(wait_raw) if not isinstance(wait_raw, str) else wait_raw.strip().lower() not in {
        "0", "false", "no", "off",
    }
    raw_timeout = data.get("timeout") if data.get("timeout") is not None else params_block.get("timeout")
    wait_timeout: float | None = None
    if raw_timeout is not None and not isinstance(raw_timeout, bool):
        try:
            wait_timeout = max(0.1, float(raw_timeout))
        except (TypeError, ValueError):
            wait_timeout = None
    dry_raw = data.get("dry_run")
    if dry_raw is None:
        dry_raw = params_block.get("dry_run", False)
    dry_run = bool(dry_raw) if not isinstance(dry_raw, str) else dry_raw.strip().lower() in {
        "1", "true", "yes", "on",
    }
    raw_source = data.get("source") if isinstance(data.get("source"), dict) else {}
    source = {**raw_source, "client": str(raw_source.get("client") or "orchestrator")}

    if task_id:
        if inputs_block:
            task_inputs = {
                key: value
                for key, value in inputs_block.items()
                if key not in {"task_id", "session_id"}
            }
        else:
            task_inputs = {key: value for key, value in data.items() if key not in _ORCH_CONTROL_KEYS}
        if not task_inputs:
            task_inputs = {
                key: value
                for key, value in params_block.items()
                if key not in _ORCH_IGNORED_PARAMS
            }
        request = TaskRunRequest(
            session_id=session_id or None,
            inputs=task_inputs,
            dry_run=dry_run,
            wait=False,
            source=source,
        )
        run = task_runner.start(task_id, request)
        if dry_run or not wait:
            return _orchestrator_task_response(run, waited=False)
        limit = wait_timeout if wait_timeout is not None else 25.0
        run = task_runner.wait_run(run.run_id, timeout=limit)
        return _orchestrator_task_response(run, waited=True, wait_timeout=limit)

    if not session_id:
        raise HTTPException(status_code=422, detail="缺少 session_id（或 task_id）")
    command_id = str(
        data.get("command_id")
        or params_block.get("command_id")
        or inputs_block.get("command_id")
        or ""
    ).strip()
    explicit_command = data.get("command") if isinstance(data.get("command"), dict) else None
    kind = str(
        data.get("kind")
        or params_block.get("kind")
        or inputs_block.get("kind")
        or ""
    ).strip()
    flat_fields: dict[str, Any] = {
        key: value for key, value in data.items() if key not in _ORCH_CONTROL_KEYS
    }
    for key, value in inputs_block.items():
        if key not in {"session_id", "command_id", "kind", "task_id"}:
            flat_fields[key] = value
    overrides = data.get("overrides") if isinstance(data.get("overrides"), dict) else {}
    overrides = dict(overrides)
    if data.get("timeout_s") is not None:
        overrides.setdefault("timeout_s", data["timeout_s"])

    command_payload: dict[str, Any] | None = None
    if explicit_command is not None:
        command_payload = dict(explicit_command)
        command_payload.update(flat_fields)
        merged_params = dict(command_payload.get("params") or {})
        if isinstance(data.get("params"), dict):
            merged_params.update(data["params"])
        if merged_params:
            command_payload["params"] = merged_params
    elif kind:
        command_payload = {"kind": kind, **flat_fields}
        if isinstance(data.get("params"), dict):
            command_payload["params"] = dict(data["params"])
        if data.get("timeout_s") is not None:
            command_payload["timeout_s"] = data["timeout_s"]
    elif not command_id:
        raise HTTPException(status_code=422, detail="缺少 command_id / kind / command / task_id")
    elif isinstance(data.get("params"), dict):
        for key, value in data["params"].items():
            if key not in _ORCH_IGNORED_PARAMS:
                overrides.setdefault(key, value)
    for key, value in flat_fields.items():
        if key not in {"target", "position", "orientation", "duration", "height", "value"}:
            overrides.setdefault(key, value)
    require_online = data.get("require_online")
    job = command_service.submit(
        session_id,
        command_id=command_id or None,
        command=command_payload,
        overrides=overrides,
        idempotency_key=data.get("idempotency_key") or None,
        source=source,
        require_online=require_online is not False,
    )
    if not wait:
        return _orchestrator_job_response(job, waited=False)
    if wait_timeout is not None:
        limit = wait_timeout
    else:
        limit = min(25.0, max(1.0, job.timeout_s + 2.0))
    job = command_service.wait_job(job.job_id, timeout=limit)
    return _orchestrator_job_response(job, waited=True, wait_timeout=limit)


# ---------------------------------------------------------------------------
# 结构化日志查询
# ---------------------------------------------------------------------------


@router.get("/log-events", response_model=LogEventPage)
def list_log_events(
    session_id: str | None = None,
    source: str | None = None,
    level: str | None = None,
    q: str | None = None,
    event: str | None = None,
    job_id: str | None = None,
    task_run_id: str | None = None,
    step_id: str | None = None,
    since_ms: int | None = None,
    until_ms: int | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
    cursor: int = Query(default=0, ge=0),
    order: str = "desc",
) -> LogEventPage:
    return query_events(
        session_id=session_id,
        source=source,
        level=level,
        q=q,
        event=event,
        job_id=job_id,
        task_run_id=task_run_id,
        step_id=step_id,
        since_ms=since_ms,
        until_ms=until_ms,
        limit=limit,
        cursor=cursor,
        order=order,
    )




