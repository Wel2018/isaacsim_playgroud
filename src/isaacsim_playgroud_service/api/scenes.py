"""场景 / watch 资源 / 原子操作 / 操作指令 REST 路由。"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ..config import USD_SUFFIXES, scenes_dir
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


_UPLOAD_STEM_RE = re.compile(r"[^A-Za-z0-9._-]+")
_USD_UPLOAD_MAX_BYTES = 300 * 1024 * 1024


@router.post("/scenes/usd-upload", response_model=SceneSummary)
async def upload_scene_usd(
    request: Request,
    filename: str = Query(..., description="本地 USD 文件名（用于确定场景 id 与后缀）"),
    overwrite: bool = Query(False, description="同名场景文件已存在时是否覆盖"),
) -> SceneSummary:
    """上传本地 USD/USDA/USDC/USDZ 到 scenes 目录，上传后即作为新场景出现在列表中。"""
    original = Path(filename.replace("\\", "/")).name.strip()
    suffix = Path(original).suffix.lower()
    if suffix not in USD_SUFFIXES:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_usd", "message": f"仅支持 {sorted(USD_SUFFIXES)} 文件：{original}"},
        )
    stem = _UPLOAD_STEM_RE.sub("_", Path(original).stem).strip("._-") or "scene"
    target = (scenes_dir() / f"{stem}{suffix}").resolve()
    scenes_root = scenes_dir().resolve()
    if not target.is_relative_to(scenes_root):
        raise HTTPException(status_code=422, detail={"code": "invalid_usd", "message": "非法文件名"})
    if target.exists() and not overwrite:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "scene_file_exists",
                "message": f"场景文件已存在：{target.name}",
                "scene_id": stem,
                "filename": target.name,
            },
        )
    data = await request.body()
    if not data:
        raise HTTPException(status_code=422, detail={"code": "empty_file", "message": "上传文件为空"})
    if len(data) > _USD_UPLOAD_MAX_BYTES:
        raise HTTPException(status_code=413, detail={"code": "file_too_large", "message": "文件超过 300MB 上限"})
    scenes_dir().mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    for summary in scene_service.list_scenes():
        if summary.id == stem:
            return summary
    raise HTTPException(status_code=500, detail={"code": "upload_failed", "message": "文件已写入但场景列表未找到"})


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
