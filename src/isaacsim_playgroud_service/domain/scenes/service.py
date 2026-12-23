"""场景目录、SQLite 场景配置、编译与运行的服务层。"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from ...config import USD_SUFFIXES, project_root, scenes_dir, scene_seeds_dir, tasks_dir
from ..commands.catalog import get_catalog
from ..models import CameraModel, ObjectModel, PoseModel, RobotModel, SceneModel, SessionConfig
from ..store import state
from ..tasks import task_loader, task_runner
from ..tasks.models import TaskRun, TaskRunRequest
from ..usd_tree import parse_usd_tree
from .compiler import CompileError, compile_instruction
from .db import scene_db, seed_from_yaml as _seed_from_yaml
from .models import (
    SCENE_SCHEMA,
    SCENE_ID_RE,
    CandidateModel,
    CompileRequest,
    CompileResponse,
    InstructionModel,
    ResourceTypesResponse,
    SceneConfigPayload,
    SceneDetail,
    SceneSummary,
)
from .resource_types import load_resource_types, recommend_candidates, type_by_id


class SceneError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _validate_scene_id(scene_id: str) -> str:
    if not SCENE_ID_RE.fullmatch(scene_id or ""):
        raise SceneError("invalid_scene_id", f"非法场景 ID：{scene_id!r}", 400)
    return scene_id


def _usd_for(scene_id: str) -> Path:
    """按场景 id 定位 USD 文件；不存在时抛 404。"""
    _validate_scene_id(scene_id)
    directory = scenes_dir()
    if directory.is_dir():
        for path in sorted(directory.iterdir()):
            if path.is_file() and path.suffix.lower() in USD_SUFFIXES and path.stem == scene_id:
                return path
    raise SceneError("unknown_scene", f"场景不存在：{scene_id}", 404)


def _usd_relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(project_root().resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _default_config(scene_id: str, usd_path: Path) -> SceneConfigPayload:
    return SceneConfigPayload(
        schema=SCENE_SCHEMA,
        id=scene_id,
        name="",
        description="",
        usd=_usd_relative(usd_path),
        session_id="",
        resources=[],
        instructions=[],
    )


def _load_config(scene_id: str, usd_path: Path) -> SceneConfigPayload:
    """从 SQLite 读取场景配置；未配置时返回带 USD 路径的默认值。"""
    default = _default_config(scene_id, usd_path)
    stored = scene_db.load(scene_id)
    if stored is None:
        return default
    stored.usd = stored.usd or default.usd
    return stored


def init_scene_db() -> None:
    """初始化 SQLite 并把随仓库提供的 YAML 种子导入（仅一次）。"""
    scene_db.init()
    _seed_from_yaml(scene_seeds_dir(), lambda scene_id: _usd_for(scene_id).is_file())


def load_scene_config(scene_id: str) -> SceneConfigPayload:
    """公开入口：读取场景配置（未配置时返回默认值）。"""
    return _load_config(scene_id, _usd_for(scene_id))


def _validate_usd_target(raw: str, scene_id: str, usd_path: Path) -> str:
    cleaned = str(raw or "").strip()
    if not cleaned:
        return _usd_relative(usd_path)
    target = Path(cleaned)
    if not target.is_absolute():
        target = project_root() / target
    resolved = target.resolve()
    scenes_root = scenes_dir().resolve()
    if not resolved.is_relative_to(scenes_root):
        raise SceneError("invalid_usd", f"USD 路径必须位于 scenes 目录内：{cleaned}")
    if resolved.suffix.lower() not in USD_SUFFIXES or not resolved.is_file():
        raise SceneError("invalid_usd", f"USD 文件不存在或后缀非法：{cleaned}")
    return _usd_relative(resolved)


def _validate_config(
    config: SceneConfigPayload, scene_id: str, usd_path: Path
) -> SceneConfigPayload:
    config.id = scene_id
    config.usd = _validate_usd_target(config.usd, scene_id, usd_path)
    types = load_resource_types()
    seen_resources: set[str] = set()
    for resource in config.resources:
        if resource.id in seen_resources:
            raise SceneError("duplicate_resource", f"资源 id 重复：{resource.id}")
        seen_resources.add(resource.id)
        spec = type_by_id(types, resource.type)
        if spec is None:
            raise SceneError("unknown_resource_type", f"未定义的资源类型：{resource.type}")
        # 每个 watch 资源默认支持所属类型的全部业务原子操作：保存时以资源类型
        # 目录为准归一化 ops，前端历史勾选状态 / 脏数据不再产生限制。
        resource.ops = [op.id for op in spec.ops]
    seen_instructions: set[str] = set()
    for instruction in config.instructions:
        if instruction.id in seen_instructions:
            raise SceneError("duplicate_instruction", f"指令 id 重复：{instruction.id}")
        seen_instructions.add(instruction.id)
        seen_steps: set[str] = set()
        for step in instruction.steps:
            if step.id in seen_steps:
                raise SceneError("duplicate_step", f"步骤 id 重复：{step.id}")
            seen_steps.add(step.id)
            resource = next((r for r in config.resources if r.id == step.resource), None)
            if resource is None:
                raise SceneError("unknown_resource", f"引用了不存在的资源：{step.resource}")
            # op 既可以是资源类型目录中的 L1 业务原子命令（默认全部支持），
            # 也可以是目录中的 L2 原子命令 kind。
            type_spec = type_by_id(types, resource.type)
            type_ops = {op.id for op in type_spec.ops} if type_spec is not None else set()
            if step.op not in type_ops and step.op not in get_catalog().kinds:
                raise SceneError(
                    "unknown_op",
                    f"资源 {resource.id}（{resource.type}）不支持操作 {step.op}，且不是已知原子命令 kind",
                )
    return config


def list_scenes() -> list[SceneSummary]:
    directory = scenes_dir()
    if not directory.is_dir():
        return []
    summaries: list[SceneSummary] = []
    for usd_path in sorted(directory.iterdir()):
        if not usd_path.is_file() or usd_path.suffix.lower() not in USD_SUFFIXES:
            continue
        scene_id = usd_path.stem
        updated = scene_db.updated_at(scene_id)
        configured = updated is not None
        summary = SceneSummary(
            id=scene_id,
            usd=_usd_relative(usd_path),
            configured=configured,
            size=usd_path.stat().st_size,
            updated_at=usd_path.stat().st_mtime,
        )
        if configured:
            cfg = scene_db.load(scene_id)
            if cfg is not None:
                summary.name = cfg.name
                summary.description = cfg.description
                summary.session_id = cfg.session_id
                summary.resources_count = len(cfg.resources)
                summary.instructions_count = len(cfg.instructions)
                summary.updated_at = max(summary.updated_at, float(updated or 0.0))
        summaries.append(summary)
    return summaries


def _watched_map(config: SceneConfigPayload) -> dict[str, str]:
    return {item.prim_path: item.id for item in config.resources}


def get_scene_detail(scene_id: str) -> SceneDetail:
    usd_path = _usd_for(scene_id)
    config = _load_config(scene_id, usd_path)
    types = load_resource_types()
    tree: dict[str, Any] | None = None
    tree_error: str | None = None
    prim_count = 0
    truncated = False
    try:
        parsed = parse_usd_tree(usd_path)
        tree = parsed["root"]
        prim_count = int(parsed.get("prim_count", 0))
        truncated = bool(parsed.get("truncated", False))
    except Exception as exc:  # noqa: BLE001 - USD 解析失败不阻断已有配置编辑
        tree_error = str(exc)
    candidates = recommend_candidates(tree, types, _watched_map(config))
    return SceneDetail(
        **config.model_dump(by_alias=True),
        usd_path=str(usd_path.resolve()),
        configured=scene_db.updated_at(scene_id) is not None,
        tree=tree,
        tree_error=tree_error,
        prim_count=prim_count,
        truncated=truncated,
        candidates=candidates,
        resource_types=types,
    )


def save_config(scene_id: str, payload: SceneConfigPayload) -> SceneConfigPayload:
    usd_path = _usd_for(scene_id)
    config = _validate_config(payload, scene_id, usd_path)
    scene_db.save(config, updated_at=time.time())
    return config


def save_resources(
    scene_id: str,
    *,
    resources: list[Any],
    name: str | None = None,
    description: str | None = None,
    session_id: str | None = None,
) -> SceneConfigPayload:
    usd_path = _usd_for(scene_id)
    current = _load_config(scene_id, usd_path)
    payload = current.model_dump(by_alias=True)
    payload["resources"] = resources
    if name is not None:
        payload["name"] = name
    if description is not None:
        payload["description"] = description
    if session_id is not None:
        payload["session_id"] = session_id
    try:
        parsed = SceneConfigPayload.model_validate(payload)
    except ValidationError as exc:
        raise SceneError("invalid_scene_config", f"资源配置校验失败：{exc}") from exc
    return save_config(scene_id, parsed)


def save_instructions(scene_id: str, instructions: list[Any]) -> SceneConfigPayload:
    usd_path = _usd_for(scene_id)
    current = _load_config(scene_id, usd_path)
    payload = current.model_dump(by_alias=True)
    payload["instructions"] = instructions
    try:
        parsed = SceneConfigPayload.model_validate(payload)
    except ValidationError as exc:
        raise SceneError("invalid_scene_config", f"指令配置校验失败：{exc}") from exc
    return save_config(scene_id, parsed)


def delete_config(scene_id: str) -> None:
    _usd_for(scene_id)
    scene_db.delete(scene_id)


def export_session(scene_id: str, config: SceneConfigPayload | None = None) -> SessionConfig:
    """把场景 watch 资源映射为运行时会话（供指令编译与执行引擎使用）。"""
    if config is None:
        config = _load_config(scene_id, _usd_for(scene_id))
    session_id = config.session_id or f"scene.{scene_id}"
    robots: list[RobotModel] = []
    objects: list[ObjectModel] = []
    cameras: list[CameraModel] = []
    object_hints = [
        list(item.position_hint)
        for item in config.resources
        if item.type == "cube" and item.position_hint and len(item.position_hint) >= 3
    ]
    look_at = (
        [round(sum(point[index] for point in object_hints) / len(object_hints), 6) for index in range(3)]
        if object_hints
        else []
    )
    for resource in config.resources:
        hint = (
            list(resource.position_hint)
            if resource.position_hint and len(resource.position_hint) >= 3
            else None
        )
        if resource.type == "robot_arm":
            robots.append(
                RobotModel(
                    id=resource.id,
                    kind="robot_arm",
                    prim_path=resource.prim_path,
                    base_pose=PoseModel(position=hint) if hint else PoseModel(),
                    capabilities=["arm.move_joints", "arm.gripper"],
                )
            )
        elif resource.type == "camera":
            cameras.append(
                CameraModel(
                    id=resource.id,
                    kind="camera",
                    prim_path=resource.prim_path,
                    position=hint or [],
                    look_at=list(look_at),
                )
            )
        else:
            objects.append(
                ObjectModel(
                    id=resource.id,
                    kind=resource.type,
                    prim_path=resource.prim_path,
                    initial_pose=PoseModel(position=hint) if hint else PoseModel(),
                )
            )
    return SessionConfig(
        schema="isaacsim-session/v1",
        id=session_id,
        name=config.name or f"场景 {scene_id}",
        launch_mode="headless",
        scene=SceneModel(scene_usd=config.usd),
        robots=robots,
        objects=objects,
        cameras=cameras,
        commands=[],
    )


def sync_session(scene_id: str) -> SessionConfig:
    """按场景当前配置生成/刷新运行时内部会话（执行页启动仿真、相机与作业查询使用）。"""
    config = _load_config(scene_id, _usd_for(scene_id))
    exported = export_session(scene_id, config)
    state.put(exported)
    return exported


def ensure_session(session_id: str, config: SceneConfigPayload, *, auto: bool = True) -> str:
    """确保任务引用的会话存在；场景自动派生时总是按最新配置刷新。"""
    if auto:
        exported = export_session(config.id or "", config)
        exported.id = session_id
        state.put(exported)
        return session_id
    try:
        state.get(session_id)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        raise SceneError("unknown_session", f"会话不存在：{session_id}", 422) from exc
    return session_id


def _find_instruction(
    config: SceneConfigPayload, instruction_id: str, override: InstructionModel | None = None
) -> InstructionModel:
    if override is not None:
        if override.id != instruction_id:
            raise SceneError(
                "unknown_instruction",
                f"临时指令 id {override.id} 与路径 {instruction_id} 不一致",
                404,
            )
        return override
    for item in config.instructions:
        if item.id == instruction_id:
            return item
    raise SceneError("unknown_instruction", f"场景 {config.id} 不存在指令：{instruction_id}", 404)


def compile_scene_instruction(
    scene_id: str, instruction_id: str, req: CompileRequest | None = None
) -> CompileResponse:
    config = _load_config(scene_id, _usd_for(scene_id))
    instruction = _find_instruction(config, instruction_id, req.instruction if req else None)
    session_id = config.session_id or f"scene.{scene_id}"
    try:
        compiled = compile_instruction(config, instruction, load_resource_types(), session_id=session_id)
    except CompileError as exc:
        return CompileResponse(valid=False, errors=[exc.as_dict()], session_id=session_id)
    return CompileResponse(
        valid=compiled.valid,
        errors=compiled.errors,
        warnings=compiled.warnings,
        task_id=compiled.task_id,
        yaml=compiled.yaml,
        commands=compiled.commands,
        plan=compiled.plan,
        inputs=compiled.inputs,
        session_id=session_id,
    )


def run_scene_instruction(
    scene_id: str, instruction_id: str, req: TaskRunRequest | None = None
) -> TaskRun:
    request = req or TaskRunRequest()
    config = _load_config(scene_id, _usd_for(scene_id))
    instruction = _find_instruction(config, instruction_id)
    session_id = request.session_id or config.session_id or f"scene.{scene_id}"
    ensure_session(session_id, config, auto=request.session_id is None)
    compiled = compile_instruction(config, instruction, load_resource_types(), session_id=session_id)
    if not compiled.valid:
        raise SceneError("task_invalid", "指令编译校验失败", 422)
    generated_dir = tasks_dir()
    generated_dir.mkdir(parents=True, exist_ok=True)
    (generated_dir / f"scene.{scene_id}.{instruction_id}.yaml").write_text(
        compiled.yaml, encoding="utf-8"
    )
    task_loader.clear_cache()
    run = task_runner.start(
        compiled.task_id,
        request.model_copy(update={"session_id": session_id}),
    )
    if request.wait:
        run = task_runner.wait_run(run.run_id, timeout=request.timeout)
    return run
