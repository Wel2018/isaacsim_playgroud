"""设置页「运行参数」REST 路由（挂在 ``/api/v1`` 前缀下）。

- ``GET  /runtime-settings``          平台信息、分组元数据与全部配置项当前值
- ``PUT  /runtime-settings``          批量保存（校验 → 写 os.environ 实时生效 → 持久化）
- ``POST /runtime-settings/reset``    清除网页覆盖（body 可指定 keys，空为全部）
- ``POST /runtime-settings/check-path`` 检查路径/Isaac 根目录是否存在
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..domain.runtime_settings import RuntimeSettingError, runtime_settings_store

router = APIRouter()


class RuntimeSettingsUpdateRequest(BaseModel):
    values: dict[str, Any]


class RuntimeSettingsResetRequest(BaseModel):
    keys: list[str] | None = None


class PathCheckRequest(BaseModel):
    value: str = ""
    kind: str = "path"


def _error(exc: RuntimeSettingError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}
    )


@router.get("/runtime-settings")
def get_runtime_settings():
    return runtime_settings_store.describe()


@router.put("/runtime-settings")
def update_runtime_settings(payload: RuntimeSettingsUpdateRequest):
    try:
        return runtime_settings_store.update(payload.values)
    except RuntimeSettingError as exc:
        raise _error(exc) from exc


@router.post("/runtime-settings/reset")
def reset_runtime_settings(payload: RuntimeSettingsResetRequest | None = None):
    keys = payload.keys if payload is not None else None
    try:
        return runtime_settings_store.reset(keys)
    except RuntimeSettingError as exc:
        raise _error(exc) from exc


@router.post("/runtime-settings/check-path")
def check_runtime_path(payload: PathCheckRequest):
    kind = payload.kind if payload.kind in {"path", "dir", "file", "isaac_root"} else "path"
    return runtime_settings_store.check_path(payload.value, kind)
