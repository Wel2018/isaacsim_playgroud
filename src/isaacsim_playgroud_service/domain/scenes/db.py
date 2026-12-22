"""场景配置的 SQLModel/SQLite 持久化与 YAML 互转。

SQLite 是网页表单配置的唯一结构化存储；YAML 只用于随仓库提供的种子与
人工备份/迁移，生成的可执行任务 YAML 由 ``compiler`` 负责。USD 文件永不写入。

表模型见 :mod:`isaacsim_playgroud_service.domain.scenes.db_models`，
引擎/会话由 :mod:`isaacsim_playgroud_service.domain.db` 统一管理。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError
from sqlmodel import select

from ..db import dispose_engine, init_db, session_scope
from .db_models import (
    InstructionRow,
    InstructionStepRow,
    SceneConfigRow,
    WatchResourceRow,
)
from .models import SCENE_SCHEMA, SceneConfigPayload


class SceneDB:
    """线程安全的场景配置库；引擎按 ``db_path()`` 惰性建立并可换库。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()

    def init(self) -> None:
        with self._lock:
            init_db()

    def load(self, scene_id: str) -> SceneConfigPayload | None:
        with self._lock, session_scope() as session:
            scene = session.get(SceneConfigRow, scene_id)
            if scene is None:
                return None
            resources = [
                {
                    "id": item.id,
                    "prim_path": item.prim_path,
                    "type": item.type,
                    "label": item.label,
                    "ops": json.loads(item.ops_json),
                    "position_hint": (
                        json.loads(item.position_hint_json)
                        if item.position_hint_json
                        else None
                    ),
                }
                for item in session.exec(
                    select(WatchResourceRow)
                    .where(WatchResourceRow.scene_id == scene_id)
                    .order_by(WatchResourceRow.seq, WatchResourceRow.id)
                ).all()
            ]
            instructions: list[dict[str, Any]] = []
            for ins in session.exec(
                select(InstructionRow)
                .where(InstructionRow.scene_id == scene_id)
                .order_by(InstructionRow.seq, InstructionRow.id)
            ).all():
                steps = [
                    {
                        "id": step.id,
                        "name": step.name,
                        "resource": step.resource,
                        "op": step.op,
                        "params": json.loads(step.params_json),
                        "duration": step.duration,
                        "timeout_s": step.timeout_s,
                        "retry": json.loads(step.retry_json) if step.retry_json else None,
                    }
                    for step in session.exec(
                        select(InstructionStepRow)
                        .where(
                            InstructionStepRow.scene_id == scene_id,
                            InstructionStepRow.instruction_id == ins.id,
                        )
                        .order_by(InstructionStepRow.seq, InstructionStepRow.id)
                    ).all()
                ]
                instructions.append(
                    {
                        "id": ins.id,
                        "name": ins.name,
                        "description": ins.description,
                        "steps": steps,
                    }
                )
            return SceneConfigPayload.model_validate(
                {
                    "schema": SCENE_SCHEMA,
                    "id": scene.scene_id,
                    "name": scene.name,
                    "description": scene.description,
                    "usd": scene.usd,
                    "session_id": scene.session_id,
                    "resources": resources,
                    "instructions": instructions,
                }
            )

    def save(self, config: SceneConfigPayload, *, updated_at: float) -> SceneConfigPayload:
        """整体替换一个场景的配置（单事务，级联清理子表）。

        插入按外键层级分批 ``flush``：主表 → 资源/指令 → 步骤，避免同事务
        “先删后建同主键主行”时 ORM 刷新顺序不确定导致外键约束失败。
        """
        scene_id = config.id or ""
        with self._lock, session_scope() as session:
            existing = session.get(SceneConfigRow, scene_id)
            if existing is not None:
                # 先落 DELETE，借助 ON DELETE CASCADE 清掉旧子表，
                # 避免与随后同主键 INSERT 的刷新顺序冲突。
                session.delete(existing)
                session.flush()

            # 第 1 层：场景主表。
            session.add(
                SceneConfigRow(
                    scene_id=scene_id,
                    name=config.name,
                    description=config.description,
                    usd=config.usd,
                    session_id=config.session_id,
                    updated_at=updated_at,
                )
            )
            session.flush()

            # 第 2 层：监控资源与指令（外键仅引用场景主表）。
            for seq, resource in enumerate(config.resources):
                session.add(
                    WatchResourceRow(
                        scene_id=scene_id,
                        id=resource.id,
                        seq=seq,
                        prim_path=resource.prim_path,
                        type=resource.type,
                        label=resource.label,
                        ops_json=json.dumps(resource.ops, ensure_ascii=False),
                        position_hint_json=(
                            json.dumps(resource.position_hint, ensure_ascii=False)
                            if resource.position_hint is not None
                            else None
                        ),
                    )
                )
            for ins_seq, instruction in enumerate(config.instructions):
                session.add(
                    InstructionRow(
                        scene_id=scene_id,
                        id=instruction.id,
                        seq=ins_seq,
                        name=instruction.name,
                        description=instruction.description,
                    )
                )
            session.flush()

            # 第 3 层：指令步骤（复合外键引用指令）。
            for instruction in config.instructions:
                for step_seq, step in enumerate(instruction.steps):
                    session.add(
                        InstructionStepRow(
                            scene_id=scene_id,
                            instruction_id=instruction.id,
                            id=step.id,
                            seq=step_seq,
                            name=step.name,
                            resource=step.resource,
                            op=step.op,
                            params_json=json.dumps(step.params, ensure_ascii=False),
                            duration=step.duration,
                            timeout_s=step.timeout_s,
                            retry_json=step.retry.model_dump_json() if step.retry else None,
                        )
                    )
            session.flush()
        return config

    def delete(self, scene_id: str) -> None:
        with self._lock, session_scope() as session:
            row = session.get(SceneConfigRow, scene_id)
            if row is not None:
                session.delete(row)

    def list_ids(self) -> list[str]:
        with self._lock, session_scope() as session:
            return list(
                session.exec(
                    select(SceneConfigRow.scene_id).order_by(SceneConfigRow.scene_id)
                ).all()
            )

    def updated_at(self, scene_id: str) -> float | None:
        with self._lock, session_scope() as session:
            row = session.get(SceneConfigRow, scene_id)
            return float(row.updated_at) if row else None

    def close(self) -> None:
        with self._lock:
            dispose_engine()


scene_db = SceneDB()


def to_yaml(config: SceneConfigPayload) -> str:
    """导出场景配置为 YAML（用于备份/迁移，不参与运行时读取）。"""
    return yaml.safe_dump(
        config.model_dump(by_alias=True), allow_unicode=True, sort_keys=False
    )


def from_yaml(text: str) -> SceneConfigPayload:
    """从 YAML 还原场景配置。"""
    payload = yaml.safe_load(text)
    if not isinstance(payload, dict):
        raise ValueError("场景配置 YAML 顶层必须是对象")
    try:
        return SceneConfigPayload.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(f"场景配置 YAML 校验失败：{exc}") from exc


def seed_from_yaml(directory: Path, usd_exists) -> int:
    """把目录中的 YAML 种子导入 SQLite（仅当场景尚无配置且 USD 已存在）。"""
    if not directory.is_dir():
        return 0
    imported = 0
    for path in sorted(directory.glob("*.yaml")):
        try:
            config = from_yaml(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        scene_id = config.id or path.stem
        if not usd_exists(scene_id) or scene_db.load(scene_id) is not None:
            continue
        config.id = scene_id
        scene_db.save(config, updated_at=path.stat().st_mtime)
        imported += 1
    return imported
