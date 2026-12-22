"""资源类型定义加载（YAML + mtime 缓存 + 内建兜底）与 watch 候选推荐。"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from ...config import configs_dir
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
    return configs_dir() / "scenes" / "resource-types.yaml"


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
                        command={"kind": "set_gripper", "target": "${resource.id}", "value": 1.0, "duration": 0.3},
                    ),
                    AtomicOpSpec(
                        id="gripper_close", label="闭合夹爪",
                        command={"kind": "set_gripper", "target": "${resource.id}", "value": 0.0, "duration": 0.3},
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


class _Cache:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.key: tuple[str, int, int] | None = None
        self.payload: ResourceTypesResponse | None = None

    def get(self) -> ResourceTypesResponse:
        path = resource_types_file()
        try:
            stat = path.stat()
            key = (str(path), stat.st_mtime_ns, stat.st_size)
        except OSError:
            key = ("missing", 0, 0)
        with self.lock:
            if self.key == key and self.payload is not None:
                return self.payload
        payload = self._load(path)
        with self.lock:
            self.key = key
            self.payload = payload
        return payload

    @staticmethod
    def _load(path: Path) -> ResourceTypesResponse:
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

    def clear(self) -> None:
        with self.lock:
            self.key = None
            self.payload = None


_cache = _Cache()


def load_resource_types() -> ResourceTypesResponse:
    return _cache.get()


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
