"""资源类型定义：SQLite 权威读取 + 包内出厂种子自愈 + 内建兜底；并负责 watch 候选推荐。

运行时唯一事实源是 ``resource_types`` 表；空库时从随包发布的
``seeds/scenes/resource-types.yaml`` 导入。``configs/scenes/resource-types.yaml``
是数据库导出的生成物。
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError
from sqlmodel import select

from ...config import configs_dir, package_seeds_dir
from ..db import session_scope
from .db_models import ResourceTypeRow
from .models import (
    RESOURCE_TYPES_SCHEMA,
    CandidateModel,
    MatchSpec,
    ParamSpec,
    AtomicOpSpec,
    ResourceTypeSpec,
    ResourceTypesResponse,
)

#: 方向枚举到世界坐标系单位向量（x=左右, y=前后, z=上下）。
AXIS_DELTAS: dict[str, list[float]] = {
    "left": [-1.0, 0.0, 0.0],
    "right": [1.0, 0.0, 0.0],
    "forward": [0.0, -1.0, 0.0],
    "back": [0.0, 1.0, 0.0],
    "up": [0.0, 0.0, 1.0],
    "down": [0.0, 0.0, -1.0],
}

#: 明显不是操作对象的 Prim 路径片段（如光照、世界、物理场景设置）。
_SKIP_PATH_PARTS = frozenset(
    {"lights", "light", "physics", "rendering", "environment", "targets", "groundplane"}
)


def resource_types_file() -> Path:
    """导出到 configs 的生成物路径（不再作为运行时读取源）。"""
    return configs_dir() / "scenes" / "resource-types.yaml"


def seed_resource_types_file() -> Path:
    """随包发布的出厂资源类型种子。"""
    return package_seeds_dir() / "scenes" / "resource-types.yaml"


def _builtin_types() -> ResourceTypesResponse:
    """资源类型文件缺失/损坏时的最小可用定义。"""
    return ResourceTypesResponse(
        schema=RESOURCE_TYPES_SCHEMA,
        description="内建最小资源类型定义",
        types=[
            ResourceTypeSpec(
                id="robot_arm",
                label="机械臂",
                match=MatchSpec(
                    prim_name_patterns=[r"(?i)(franka|panda|arm|robot)"],
                    prim_types=["articulationroot", "xform"],
                ),
                ops=[
                    AtomicOpSpec(
                        id="ee_up",
                        label="末端上移",
                        params=[
                            ParamSpec(
                                id="distance", label="距离", type="number",
                                unit="m", default=0.1, min=0.0, required=True,
                            )
                        ],
                        command={
                            "kind": "arm.move_by",
                            "target": "${resource.id}",
                            "params": {"delta": [0, 0, "${params.distance}"]},
                        },
                    ),
                    AtomicOpSpec(
                        id="gripper_open", label="张开夹爪",
                        command={"kind": "arm.set_gripper", "target": "${resource.id}", "value": 1.0, "duration": 0.3},
                    ),
                    AtomicOpSpec(
                        id="gripper_close", label="闭合夹爪",
                        command={"kind": "arm.set_gripper", "target": "${resource.id}", "value": 0.0, "duration": 0.3},
                    ),
                ],
            ),
            ResourceTypeSpec(
                id="cube",
                label="方块 / 可操作物体",
                match=MatchSpec(
                    prim_name_patterns=[r"(?i)(block|cube|box|object)"],
                    prim_types=["xform", "cube"],
                ),
                ops=[
                    AtomicOpSpec(
                        id="move_by",
                        label="相对移动",
                        params=[
                            ParamSpec(
                                id="axis", label="方向", type="enum",
                                enum=list(AXIS_DELTAS), default="left", required=True,
                            ),
                            ParamSpec(
                                id="distance", label="距离", type="number",
                                unit="m", default=0.1, min=0.0, required=True,
                            ),
                        ],
                        command={
                            "kind": "object.move_by",
                            "target": "${resource.id}",
                            "params": {"delta": "${axis.distance_delta}"},
                        },
                    ),
                    AtomicOpSpec(
                        id="get_pose", label="读取位姿",
                        command={"kind": "object.get_pose", "target": "${resource.id}"},
                    ),
                ],
            ),
            ResourceTypeSpec(
                id="camera",
                label="相机",
                match=MatchSpec(
                    prim_name_patterns=[r"(?i)(camera|cam)"], prim_types=["camera"]
                ),
                ops=[
                    AtomicOpSpec(
                        id="capture",
                        label="抓拍",
                        command={"kind": "camera.capture", "target": "${resource.id}"},
                    )
                ],
            ),
        ],
    )


# ---- 数据库仓储 -------------------------------------------------------------

def list_resource_type_rows() -> list[dict[str, Any]]:
    with session_scope() as session:
        rows = session.exec(
            select(ResourceTypeRow).order_by(
                ResourceTypeRow.sort_order, ResourceTypeRow.type_id
            )
        ).all()
        return [
            {
                "type_id": row.type_id,
                "label": row.label,
                "description": row.description,
                "match": json.loads(row.match_json or "{}"),
                "ops": json.loads(row.ops_json or "[]"),
                "sort_order": row.sort_order,
                "updated_at": row.updated_at,
            }
            for row in rows
        ]


def upsert_resource_type_row(item: dict[str, Any]) -> None:
    with session_scope() as session:
        session.merge(
            ResourceTypeRow(
                type_id=item["type_id"],
                label=item.get("label", ""),
                description=item.get("description", ""),
                match_json=json.dumps(item.get("match") or {}, ensure_ascii=False),
                ops_json=json.dumps(item.get("ops") or [], ensure_ascii=False),
                sort_order=int(item.get("sort_order", 0)),
                updated_at=time.time(),
            )
        )


def _write_type_row(type_id: str, label: str, description: str, match: Any, ops: list[Any], sort_order: int) -> None:
    upsert_resource_type_row(
        {
            "type_id": type_id,
            "label": label,
            "description": description,
            "match": match or {},
            "ops": ops or [],
            "sort_order": sort_order,
        }
    )


def update_resource_op(type_id: str, op_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    """局部更新某个资源类型下的一个业务原子命令（L1 op），整体校验后落库并刷新缓存。

    ``id`` 是场景资源 ``ops`` 列表与已保存步骤的稳定引用，不允许通过此接口修改。
    返回更新后的 op（JSON 友好 dict）；类型/op 不存在时抛 ``KeyError``。
    """
    rows = list_resource_type_rows()
    row = next((item for item in rows if item["type_id"] == type_id), None)
    if row is None:
        raise KeyError(f"资源类型不存在：{type_id}")
    ops = row.get("ops") or []
    index = next((i for i, op in enumerate(ops) if str(op.get("id")) == op_id), -1)
    if index < 0:
        raise KeyError(f"资源类型 {type_id} 不存在操作：{op_id}")
    merged = {**ops[index], **patch, "id": op_id}
    validated = AtomicOpSpec.model_validate(merged)
    ops[index] = validated.model_dump()
    _write_type_row(
        row["type_id"], row.get("label") or type_id, row.get("description") or "",
        row.get("match"), ops, int(row.get("sort_order") or 0),
    )
    reload_resource_types()
    return validated.model_dump(mode="json", exclude_none=True)


def create_resource_op(type_id: str, op_data: dict[str, Any]) -> dict[str, Any]:
    """在指定资源类型下新增一个业务原子命令（L1 op）。

    类型不存在抛 ``KeyError``；同类型下 op id 重复抛 ``ValueError``；
    结构经 :class:`AtomicOpSpec` 校验，非法时透传 pydantic ValidationError。
    """
    rows = list_resource_type_rows()
    row = next((item for item in rows if item["type_id"] == type_id), None)
    if row is None:
        raise KeyError(f"资源类型不存在：{type_id}")
    ops = list(row.get("ops") or [])
    op_id = str(op_data.get("id") or "").strip()
    if any(str(op.get("id")) == op_id for op in ops):
        raise ValueError(f"资源类型 {type_id} 下已存在操作：{op_id}")
    payload = dict(op_data)
    payload["id"] = op_id
    validated = AtomicOpSpec.model_validate(payload)
    ops.append(validated.model_dump())
    _write_type_row(
        row["type_id"], row.get("label") or type_id, row.get("description") or "",
        row.get("match"), ops, int(row.get("sort_order") or 0),
    )
    reload_resource_types()
    return validated.model_dump(mode="json", exclude_none=True)


def delete_resource_op(type_id: str, op_id: str) -> bool:
    """删除一个业务原子命令；返回是否实际删除。类型不存在抛 ``KeyError``。"""
    rows = list_resource_type_rows()
    row = next((item for item in rows if item["type_id"] == type_id), None)
    if row is None:
        raise KeyError(f"资源类型不存在：{type_id}")
    ops = row.get("ops") or []
    remaining = [op for op in ops if str(op.get("id")) != op_id]
    if len(remaining) == len(ops):
        return False
    _write_type_row(
        row["type_id"], row.get("label") or type_id, row.get("description") or "",
        row.get("match"), remaining, int(row.get("sort_order") or 0),
    )
    reload_resource_types()
    return True


def seed_resource_types(force: bool = False) -> int:
    """从包内出厂种子导入资源类型；已有行且非 force 时跳过。返回写入条数。"""
    if list_resource_type_rows() and not force:
        return 0
    response = _load_yaml_file(seed_resource_types_file())
    for index, spec in enumerate(response.types):
        upsert_resource_type_row(
            {
                "type_id": spec.id,
                "label": spec.label,
                "description": spec.description,
                "match": spec.match.model_dump(),
                "ops": [op.model_dump() for op in spec.ops],
                "sort_order": index,
            }
        )
    _cache.clear()
    return len(response.types)


def _response_from_rows(rows: list[dict[str, Any]]) -> ResourceTypesResponse:
    types = [
        {
            "id": row["type_id"],
            "label": row.get("label") or row["type_id"],
            "description": row.get("description") or "",
            "match": row.get("match") or {},
            "ops": row.get("ops") or [],
        }
        for row in rows
    ]
    return ResourceTypesResponse.model_validate(
        {"schema": RESOURCE_TYPES_SCHEMA, "types": types}
    )


def _load_yaml_file(path: Path) -> ResourceTypesResponse:
    if not path.is_file():
        fallback = _builtin_types()
        fallback.warning = f"未找到资源类型定义 {path}，已回退内建最小定义"
        return fallback
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        fallback = _builtin_types()
        fallback.warning = f"资源类型定义读取失败：{exc}，已回退内建最小定义"
        return fallback
    if not isinstance(raw, dict):
        fallback = _builtin_types()
        fallback.warning = "资源类型定义顶层必须是对象，已回退内建最小定义"
        return fallback
    try:
        return ResourceTypesResponse.model_validate(raw)
    except ValidationError as exc:
        fallback = _builtin_types()
        fallback.warning = f"资源类型定义校验失败：{exc}，已回退内建最小定义"
        return fallback


class _Cache:
    """进程内缓存；种子/写操作后由 :func:`reload_resource_types` 显式失效。"""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.payload: ResourceTypesResponse | None = None

    def get(self) -> ResourceTypesResponse:
        with self.lock:
            if self.payload is not None:
                return self.payload
        payload = self._load()
        with self.lock:
            self.payload = payload
        return payload

    @staticmethod
    def _load() -> ResourceTypesResponse:
        try:
            rows = list_resource_type_rows()
        except Exception:
            # 表未建/引擎未就绪（模块导入期、测试建库前）等：回退出厂种子。
            rows = []
        if rows:
            try:
                return _response_from_rows(rows)
            except ValidationError as exc:
                fallback = _load_yaml_file(seed_resource_types_file())
                fallback.warning = f"数据库资源类型校验失败：{exc}，已回退出厂种子"
                return fallback
        return _load_yaml_file(seed_resource_types_file())

    def clear(self) -> None:
        with self.lock:
            self.payload = None


_cache = _Cache()


def load_resource_types() -> ResourceTypesResponse:
    return _cache.get()


def reload_resource_types() -> ResourceTypesResponse:
    _cache.clear()
    return _cache.get()


def resource_types_export_document() -> dict[str, Any]:
    """数据库当前内容的可导出文档（与出厂种子 YAML / 接口响应同构）。"""
    return load_resource_types().model_dump(mode="json", exclude_none=True)


def type_by_id(types: ResourceTypesResponse, type_id: str) -> ResourceTypeSpec | None:
    for item in types.types:
        if item.id == type_id:
            return item
    return None


def _score_prim(prim: dict[str, Any], spec: ResourceTypeSpec) -> tuple[float, str]:
    """按 prim 名称正则与类型包含匹配打分，返回 (置信度, 建议 id)。"""
    name = str(prim.get("name") or "")
    prim_type = str(prim.get("type") or "").strip().lower()
    score = 0.0
    for pattern in spec.match.prim_name_patterns:
        try:
            if re.search(pattern, name):
                score = max(score, 0.85)
                break
        except re.error:
            continue
    for wanted in spec.match.prim_types:
        token = str(wanted).strip().lower()
        if token and token in prim_type:
            score = max(score, 0.6 if score < 0.85 else score)
            break
    if score >= 0.85 and prim_type:
        score = min(1.0, score + 0.05)
    suggested_id = _suggest_id(name, spec.id)
    return score, suggested_id


def _suggest_id(name: str, type_id: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_").lower()
    if not slug:
        slug = type_id
    prefix = {"robot_arm": "arm", "cube": "block", "camera": "cam"}.get(type_id, type_id)
    return f"{prefix}_{slug}" if not slug.startswith(prefix) else slug


def recommend_candidates(
    tree: dict[str, Any] | None,
    types: ResourceTypesResponse,
    watched: dict[str, str] | None = None,
) -> list[CandidateModel]:
    """遍历 USD Prim 树，生成 watch 候选推荐。"""
    if not tree:
        return []
    watched = watched or {}
    candidates: list[CandidateModel] = []

    def walk(node: dict[str, Any]) -> None:
        path = str(node.get("path") or "/")
        name = str(node.get("name") or "")
        prim_type = str(node.get("type") or "")
        parts = [part.lower() for part in path.split("/") if part]
        if (
            name
            and path.lower() not in {"/", "/world"}
            and not any(part in _SKIP_PATH_PARTS for part in parts)
        ):
            best: tuple[float, str, str] = (0.0, "", "")
            for spec in types.types:
                score, suggested_id = _score_prim(node, spec)
                if score > best[0]:
                    best = (score, spec.id, suggested_id)
            if best[0] > 0.0:
                resource_id = watched.get(path, "")
                candidates.append(
                    CandidateModel(
                        prim_path=path,
                        name=name,
                        type=prim_type,
                        suggested_type=best[1],
                        confidence=round(best[0], 2),
                        suggested_id=resource_id or best[2],
                        watched=bool(resource_id),
                        resource_id=resource_id,
                    )
                )
        for child in node.get("children") or []:
            if isinstance(child, dict):
                walk(child)

    walk(tree)
    candidates.sort(key=lambda item: (-item.confidence, item.prim_path))
    return candidates
