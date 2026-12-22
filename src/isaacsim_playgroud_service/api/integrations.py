"""集成中心 RESTful 路由。

资源一览（均挂在 ``/api/v1`` 前缀下）：

- ``/atomic-commands``        底层原子命令目录（只读 + 展示字段 PATCH）
- ``/node-types``             对外节点类型 CRUD
- ``/node-types/group``       节点分组元数据 GET/PUT
- ``/robot-resources``        机器人资源实例 CRUD
- ``/robot-resource-definition``  servers/models 文档 GET/PUT
- ``/integrations/generate``  生成两份导入 YAML（预览 + 可选写回 configs）
- ``/integrations/*.yaml``    直接下载最新生成的 YAML
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from ..domain.integrations.models import (
    NODE_TYPES_FILENAME,
    ROBOT_RESOURCES_FILENAME,
    AtomicCommandUpdate,
    GenerateRequest,
    GenerateResponse,
    NodeTypeCreate,
    NodeTypeGroup,
    NodeTypeUpdate,
    RobotDefinition,
    RobotResourceCreate,
    RobotResourceSyncRequest,
    RobotResourceUpdate,
)
from ..domain.commands.catalog import get_catalog
from ..domain.integrations.service import IntegrationError, integration_service

router = APIRouter()


def _error(exc: IntegrationError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}
    )


def _yaml_download(filename: str, content: str) -> Response:
    return Response(
        content=content.encode("utf-8"),
        media_type="application/yaml; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# 原子命令
# ---------------------------------------------------------------------------

@router.get("/atomic-commands")
def list_atomic_commands(category: str | None = None, active: bool | None = None):
    items = integration_service.list_commands()
    if category:
        items = [item for item in items if item.get("category") == category]
    if active is not None:
        items = [item for item in items if bool(item.get("is_active")) == active]
    return {
        "items": items,
        "total": len(items),
        "flags_meta": get_catalog().flags_meta,
        "category_meta": get_catalog().category_meta,
    }


@router.post("/atomic-commands/sync-builtin")
def sync_builtin_commands():
    return integration_service.sync_builtin_commands()


@router.get("/atomic-commands/{kind}")
def get_atomic_command(kind: str):
    try:
        return integration_service.get_command(kind)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.patch("/atomic-commands/{kind}")
def update_atomic_command(kind: str, payload: AtomicCommandUpdate):
    try:
        return integration_service.update_command(kind, payload)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.get("/atomic-commands/{kind}/node-template")
def atomic_command_node_template(kind: str):
    """返回由该原子命令生成节点类型的预填草稿（不落库）。"""
    try:
        return integration_service.command_node_template(kind)
    except IntegrationError as exc:
        raise _error(exc) from exc


# ---------------------------------------------------------------------------
# 节点类型
# ---------------------------------------------------------------------------

@router.get("/node-types/group")
def get_node_type_group():
    return integration_service.get_group()


@router.put("/node-types/group")
def put_node_type_group(group: NodeTypeGroup):
    return integration_service.update_group(group)


@router.get("/node-types")
def list_node_types():
    items = integration_service.list_node_types()
    return {"items": items, "total": len(items)}


@router.post("/node-types", status_code=201)
def create_node_type(payload: NodeTypeCreate):
    try:
        return integration_service.create_node_type(payload)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.get("/node-types/{uuid}")
def get_node_type(uuid: str):
    try:
        return integration_service.get_node_type(uuid)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.put("/node-types/{uuid}")
def update_node_type(uuid: str, payload: NodeTypeUpdate):
    try:
        return integration_service.update_node_type(uuid, payload)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.delete("/node-types/{uuid}", status_code=204)
def delete_node_type(uuid: str):
    try:
        integration_service.delete_node_type(uuid)
    except IntegrationError as exc:
        raise _error(exc) from exc


# ---------------------------------------------------------------------------
# 机器人资源
# ---------------------------------------------------------------------------

@router.get("/robot-resource-definition")
def get_robot_resource_definition():
    return integration_service.get_definition()


@router.put("/robot-resource-definition")
def put_robot_resource_definition(definition: RobotDefinition):
    try:
        return integration_service.update_definition(definition)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.get("/robot-resources")
def list_robot_resources():
    items = integration_service.list_robot_resources()
    return {"items": items, "total": len(items)}


@router.post("/robot-resources", status_code=201)
def create_robot_resource(payload: RobotResourceCreate):
    try:
        return integration_service.create_robot_resource(payload)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.get("/robot-resources/scene-options")
def list_robot_resource_scene_options():
    """联动弹窗的场景候选（id/名称/配置状态/资源数）。"""
    try:
        return {"items": integration_service.list_scene_options()}
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.get("/robot-resources/sync-preview")
def preview_robot_resource_sync(scene_id: str | None = None):
    """预览场景机械臂资源与集成中心资源的差异（不写库）。"""
    try:
        return integration_service.preview_robot_resource_sync(scene_id)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.post("/robot-resources/sync-from-scene")
def sync_robot_resources_from_scene(payload: RobotResourceSyncRequest):
    """按场景对账：补齐缺失机械臂、对齐名称，并停用/删除多余机械臂资源。"""
    try:
        return integration_service.sync_robot_resources_from_scene(payload)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.get("/robot-resources/{uuid}")
def get_robot_resource(uuid: str):
    try:
        return integration_service.get_robot_resource(uuid)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.put("/robot-resources/{uuid}")
def update_robot_resource(uuid: str, payload: RobotResourceUpdate):
    try:
        return integration_service.update_robot_resource(uuid, payload)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.delete("/robot-resources/{uuid}", status_code=204)
def delete_robot_resource(uuid: str):
    try:
        integration_service.delete_robot_resource(uuid)
    except IntegrationError as exc:
        raise _error(exc) from exc


# ---------------------------------------------------------------------------
# YAML 生成 / 下载
# ---------------------------------------------------------------------------

@router.post("/integrations/generate", response_model=GenerateResponse)
def generate_yaml(payload: GenerateRequest):
    try:
        return integration_service.generate(payload)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.get("/integrations/node-types.yaml")
def download_node_types_yaml() -> Response:
    try:
        text, _count = integration_service.build_node_types_yaml()
    except IntegrationError as exc:
        raise _error(exc) from exc
    return _yaml_download(NODE_TYPES_FILENAME, text)


@router.get("/integrations/robot-resources.yaml")
def download_robot_resources_yaml() -> Response:
    try:
        text, _count = integration_service.build_robot_resources_yaml()
    except IntegrationError as exc:
        raise _error(exc) from exc
    return _yaml_download(ROBOT_RESOURCES_FILENAME, text)
