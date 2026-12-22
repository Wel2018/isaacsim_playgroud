"""场景 / watch 资源 / 原子操作 / 操作指令 REST 路由。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ..domain.scenes import resource_types, scene_service
from ..domain.scenes.db import from_yaml, to_yaml
from ..domain.scenes.models import (
    CompileRequest,
    CompileResponse,
    ResourceTypesResponse,
    SceneConfigPayload,
    SceneDetail,
    SceneSummary,
)
from ..domain.scenes.service import SceneError, load_scene_config
from ..domain.models import SessionConfig
from ..domain.tasks.models import TaskRun, TaskRunRequest

router = APIRouter()


class ResourcesSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    description: str | None = None
    session_id: str | None = None
    resources: list = Field(default_factory=list)


class InstructionsSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instructions: list = Field(default_factory=list)


def _scene_error(exc: SceneError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}
    )


@router.get("/resource-types", response_model=ResourceTypesResponse)
def get_resource_types() -> ResourceTypesResponse:
    return resource_types.load_resource_types()


@router.get("/scenes", response_model=list[SceneSummary])
def list_scenes() -> list[SceneSummary]:
    return scene_service.list_scenes()


@router.get("/scenes/{scene_id}", response_model=SceneDetail)
def get_scene(scene_id: str) -> SceneDetail:
    try:
        return scene_service.get_scene_detail(scene_id)
    except SceneError as exc:
        raise _scene_error(exc) from exc


@router.put("/scenes/{scene_id}", response_model=SceneConfigPayload)
def put_scene(scene_id: str, payload: SceneConfigPayload) -> SceneConfigPayload:
    try:
        return scene_service.save_config(scene_id, payload)
    except SceneError as exc:
        raise _scene_error(exc) from exc


@router.get("/scenes/{scene_id}/export")
def export_scene_yaml(scene_id: str) -> Response:
    """导出场景表单配置为 YAML（备份/迁移格式）。"""
    try:
        config = load_scene_config(scene_id)
    except SceneError as exc:
        raise _scene_error(exc) from exc
    return Response(
        content=to_yaml(config),
        media_type="application/yaml",
        headers={"Content-Disposition": f'attachment; filename="{scene_id}.scene.yaml"'},
    )


@router.put("/scenes/{scene_id}/import", response_model=SceneConfigPayload)
async def import_scene_yaml(scene_id: str, request: Request) -> SceneConfigPayload:
    """从 YAML 文本导入场景配置（覆盖 SQLite 中现有配置）。"""
    try:
        config = from_yaml((await request.body()).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        return scene_service.save_config(scene_id, config)
    except SceneError as exc:
        raise _scene_error(exc) from exc


@router.delete("/scenes/{scene_id}", status_code=204)
def delete_scene(scene_id: str) -> None:
    try:
        scene_service.delete_config(scene_id)
    except SceneError as exc:
        raise _scene_error(exc) from exc


@router.put("/scenes/{scene_id}/resources", response_model=SceneConfigPayload)
def put_scene_resources(scene_id: str, req: ResourcesSaveRequest) -> SceneConfigPayload:
    try:
        return scene_service.save_resources(
            scene_id,
            resources=req.resources,
            name=req.name,
            description=req.description,
            session_id=req.session_id,
        )
    except SceneError as exc:
        raise _scene_error(exc) from exc


@router.put("/scenes/{scene_id}/instructions", response_model=SceneConfigPayload)
def put_scene_instructions(scene_id: str, req: InstructionsSaveRequest) -> SceneConfigPayload:
    try:
        return scene_service.save_instructions(scene_id, req.instructions)
    except SceneError as exc:
        raise _scene_error(exc) from exc


@router.post("/scenes/{scene_id}/session", response_model=SessionConfig)
def sync_scene_session(scene_id: str) -> SessionConfig:
    """按场景当前配置生成/刷新运行时内部会话（执行页启动仿真与相机查询使用）。"""
    try:
        return scene_service.sync_session(scene_id)
    except SceneError as exc:
        raise _scene_error(exc) from exc


@router.post(
    "/scenes/{scene_id}/instructions/{instruction_id}/compile",
    response_model=CompileResponse,
)
def compile_scene_instruction(
    scene_id: str, instruction_id: str, req: CompileRequest | None = None
) -> CompileResponse:
    try:
        return scene_service.compile_scene_instruction(scene_id, instruction_id, req)
    except SceneError as exc:
        raise _scene_error(exc) from exc


@router.post("/scenes/{scene_id}/instructions/{instruction_id}/run", response_model=TaskRun)
def run_scene_instruction(
    scene_id: str, instruction_id: str, req: TaskRunRequest | None = None
) -> TaskRun:
    try:
        return scene_service.run_scene_instruction(scene_id, instruction_id, req)
    except SceneError as exc:
        raise _scene_error(exc) from exc
