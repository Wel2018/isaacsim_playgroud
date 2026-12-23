"""集成中心 RESTful 路由。

资源一览（均挂在 ``/api/v1`` 前缀下）：

- ``/atomic-commands``        两层命令目录：L2 原子命令 + L1 资源类型业务原子命令
- ``/node-types``             （兼容保留）历史节点类型 CRUD；新节点类型由命令 1:1 投影
- ``/robot-resources``        机器人资源实例 CRUD + 场景同步
- ``/integrations/preview/{target}``  生成预览（表格 items + YAML 双视图）
- ``/integrations/generate``  生成四类 YAML（预览 + 可选写回 configs）
- ``/integrations/export-configs``    全量导出 DB -> configs
- ``/integrations/*.yaml``    直接下载最新生成的 YAML
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from ..domain.integrations.models import (
    NODE_TYPES_FILENAME,
    ROBOT_RESOURCES_FILENAME,
    AtomicCommandCreate,
    AtomicCommandUpdate,
    GenerateRequest,
    GenerateResponse,
    NodeTypeCreate,
    NodeTypeGroup,
    NodeTypeUpdate,
    ResourceOpCreate,
    ResourceOpUpdate,
    RobotDefinition,
    RobotResourceCreate,
    RobotResourceSyncRequest,
    RobotResourceUpdate,
)
from ..domain.commands.catalog import get_catalog
from ..domain.integrations.service import IntegrationError, integration_service

router = APIRouter()


def _error(exc: IntegrationError) -> HTTPException:
    detail: dict[str, Any] = {"code": exc.code, "message": exc.message}
    if exc.details:
        detail.update(exc.details)
    return HTTPException(status_code=exc.status_code, detail=detail)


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
    integration_service.ensure()
    items = integration_service.list_commands()
    if category:
        items = [item for item in items if item.get("category") == category]
    if active is not None:
        items = [item for item in items if bool(item.get("is_active")) == active]
    # L1 业务原子命令不受 L2 分类/启停过滤影响，始终全量下发供前端两层展示。
    resource_ops = integration_service.list_resource_ops()
    return {
        "items": items,
        "total": len(items),
        "resource_ops": resource_ops,
        "resource_ops_total": len(resource_ops),
        "flags_meta": get_catalog().flags_meta,
        "category_meta": get_catalog().category_meta,
    }


@router.post("/atomic-commands/sync-builtin")
def sync_builtin_commands():
    return integration_service.sync_builtin_commands()


@router.post("/atomic-commands", status_code=201)
def create_atomic_command(payload: AtomicCommandCreate):
    """新增自定义底层原子命令（L2）。"""
    try:
        return integration_service.create_command(payload)
    except IntegrationError as exc:
        raise _error(exc) from exc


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


@router.get("/atomic-commands/{kind}/references")
def get_atomic_command_references(kind: str):
    """引用分析：该命令被哪些 L1 业务原子命令与已保存指令步骤使用。"""
    try:
        return integration_service.command_references(kind)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.delete("/atomic-commands/{kind}")
def delete_atomic_command(
    kind: str,
    cascade_steps: bool = False,
    cascade_ops: bool = False,
):
    """删除 L2 命令；默认带引用保护，显式传 cascade_* 时级联删除步骤/业务原子命令。"""
    try:
        return integration_service.delete_command(
            kind, cascade_steps=cascade_steps, cascade_ops=cascade_ops
        )
    except IntegrationError as exc:
        raise _error(exc) from exc


# ---------------------------------------------------------------------------
# 资源类型业务原子命令（L1 op）编辑/删除
# ---------------------------------------------------------------------------

@router.get("/resource-types/{type_id}/ops/{op_id}/references")
def get_resource_op_references(type_id: str, op_id: str):
    """引用分析：该业务原子命令被哪些已保存指令步骤使用。"""
    try:
        return integration_service.op_references(type_id, op_id)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.post("/resource-types/{type_id}/ops", status_code=201)
def create_resource_op(type_id: str, payload: ResourceOpCreate):
    """在指定资源类型下新增业务原子命令（L1 op）。"""
    try:
        return integration_service.create_resource_op(type_id, payload)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.patch("/resource-types/{type_id}/ops/{op_id}")
def update_resource_op(type_id: str, op_id: str, payload: ResourceOpUpdate):
    try:
        return integration_service.update_resource_op(type_id, op_id, payload)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.delete("/resource-types/{type_id}/ops/{op_id}")
def delete_resource_op(type_id: str, op_id: str, cascade_steps: bool = False):
    """删除 L1 操作；默认带步骤引用保护，cascade_steps=true 时级联删除引用步骤。"""
    try:
        return integration_service.delete_resource_op(
            type_id, op_id, cascade_steps=cascade_steps
        )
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


@router.get("/integrations/preview/{target}")
def preview_document(target: str):
    """生成预览弹窗：同时返回表格行 items 与 yaml 文本。"""
    try:
        return integration_service.preview_document(target)
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.post("/integrations/export-configs")
def export_configs():
    """手动全量导出：DB 四类文档 + 场景种子镜像写入 configs。"""
    try:
        return {"documents": integration_service.export_all_to_configs()}
    except IntegrationError as exc:
        raise _error(exc) from exc


@router.get("/integrations/atomic-commands.yaml")
def download_atomic_commands_yaml() -> Response:
    try:
        text, _count = integration_service.build_atomic_commands_yaml()
    except IntegrationError as exc:
        raise _error(exc) from exc
    return _yaml_download("atomic-commands.yaml", text)


@router.get("/integrations/resource-types.yaml")
def download_resource_types_yaml() -> Response:
    try:
        text, _count = integration_service.build_resource_types_yaml()
    except IntegrationError as exc:
        raise _error(exc) from exc
    return _yaml_download("resource-types.yaml", text)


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
