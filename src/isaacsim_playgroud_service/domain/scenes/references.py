"""跨场景扫描已保存指令步骤的引用关系，并提供级联删除 / 默认值回填。

集成中心删除或修改 L2 原子命令、L1 业务原子命令时，需要回答：

- 哪些已保存场景的哪些指令步骤正在直接使用该 kind；
- 哪些步骤通过 L1 业务原子命令（其 ``command.kind`` 指向该命令）间接使用；
- 用户选择级联时，按稳定身份 ``(scene_id, instruction_id, step_id)`` 删除步骤；
- 命令/操作新增带默认值的参数后，给缺失该参数的引用步骤回填默认值。

本模块只依赖 :data:`scene_db` 仓储，不接触 HTTP 层，避免与集成服务形成循环导入。
"""

from __future__ import annotations

import time
from typing import Any

from .db import scene_db
from .models import InstructionModel, InstructionStep, SceneConfigPayload

#: (resource_type, op_id) 二元组集合，标识映射到同一 L2 kind 的 L1 业务原子命令。
OpKey = tuple[str, str]


def _resource_type(config: SceneConfigPayload, resource_id: str) -> str:
    for resource in config.resources:
        if resource.id == resource_id:
            return resource.type
    return ""


def _step_ref(
    scene_id: str,
    scene_name: str,
    instruction: InstructionModel,
    step: InstructionStep,
    via: str,
    resolved_kind: str = "",
) -> dict[str, Any]:
    return {
        "scene_id": scene_id,
        "scene_name": scene_name or scene_id,
        "instruction_id": instruction.id,
        "instruction_name": instruction.name or instruction.id,
        "step_id": step.id,
        "step_name": step.name or "",
        "resource": step.resource,
        "op": step.op,
        "via": via,
        "resolved_kind": resolved_kind,
    }


def find_command_step_refs(kind: str, l1_op_keys: set[OpKey]) -> list[dict[str, Any]]:
    """查找引用某 L2 命令的全部已保存步骤。

    命中路径有两种：

    - ``direct``：步骤的 ``op`` 直接就是 ``kind``（指令页直选底层原子命令）；
    - ``l1``：步骤使用某 L1 业务原子命令，而该操作的 ``command.kind == kind``。
    """
    refs: list[dict[str, Any]] = []
    for scene_id in scene_db.list_ids():
        config = scene_db.load(scene_id)
        if config is None:
            continue
        for instruction in config.instructions:
            for step in instruction.steps:
                if step.op == kind:
                    refs.append(
                        _step_ref(scene_id, config.name, instruction, step, "direct", kind)
                    )
                    continue
                resource_type = _resource_type(config, step.resource)
                if (resource_type, step.op) in l1_op_keys:
                    refs.append(
                        _step_ref(scene_id, config.name, instruction, step, "l1", kind)
                    )
    return refs


def find_op_step_refs(type_id: str, op_id: str) -> list[dict[str, Any]]:
    """查找使用某 L1 业务原子命令（限定同类型资源）的全部已保存步骤。"""
    refs: list[dict[str, Any]] = []
    for scene_id in scene_db.list_ids():
        config = scene_db.load(scene_id)
        if config is None:
            continue
        for instruction in config.instructions:
            for step in instruction.steps:
                resource_type = _resource_type(config, step.resource)
                if resource_type == type_id and step.op == op_id:
                    refs.append(_step_ref(scene_id, config.name, instruction, step, "l1"))
    return refs


def delete_steps(refs: list[dict[str, Any]]) -> int:
    """按引用描述级联删除步骤；同一 scene 只整体保存一次。返回实际删除条数。"""
    grouped: dict[str, dict[str, set[str]]] = {}
    for ref in refs:
        scene_id = str(ref.get("scene_id") or "")
        instruction_id = str(ref.get("instruction_id") or "")
        step_id = str(ref.get("step_id") or "")
        if not (scene_id and instruction_id and step_id):
            continue
        grouped.setdefault(scene_id, {}).setdefault(instruction_id, set()).add(step_id)

    deleted = 0
    for scene_id, instructions_map in grouped.items():
        config = scene_db.load(scene_id)
        if config is None:
            continue
        changed = False
        for instruction in config.instructions:
            dead_steps = instructions_map.get(instruction.id)
            if not dead_steps:
                continue
            before = len(instruction.steps)
            instruction.steps = [
                step for step in instruction.steps if step.id not in dead_steps
            ]
            deleted += before - len(instruction.steps)
            changed = True
        if changed:
            scene_db.save(config, updated_at=time.time())
    return deleted


def backfill_steps(
    defaults: dict[str, Any],
    *,
    kind: str | None = None,
    l1_op_keys: set[OpKey] | None = None,
    type_id: str | None = None,
    op_id: str | None = None,
) -> dict[str, Any]:
    """给匹配且缺少对应参数的已保存步骤回填默认值。

    匹配方式二选一：

    - 命令维度：``kind`` 直选或命中 ``l1_op_keys`` 中的 L1 操作；
    - 操作维度：资源类型为 ``type_id`` 且步骤 op 为 ``op_id``。

    只填补步骤 ``params`` 中**不存在**的键，不覆盖用户已保存的取值。
    """
    if not defaults:
        return {"steps": 0, "fields": []}
    filled_steps = 0
    filled_fields: set[str] = set()

    for scene_id in scene_db.list_ids():
        config = scene_db.load(scene_id)
        if config is None:
            continue
        scene_changed = False
        for instruction in config.instructions:
            for step in instruction.steps:
                matched = False
                if kind is not None:
                    if step.op == kind:
                        matched = True
                    elif l1_op_keys:
                        resource_type = _resource_type(config, step.resource)
                        if (resource_type, step.op) in l1_op_keys:
                            matched = True
                elif type_id is not None and op_id is not None:
                    resource_type = _resource_type(config, step.resource)
                    if resource_type == type_id and step.op == op_id:
                        matched = True
                if not matched:
                    continue

                step_changed = False
                for name, value in defaults.items():
                    if value is None or name in step.params:
                        continue
                    step.params[name] = value
                    filled_fields.add(name)
                    step_changed = True
                if step_changed:
                    filled_steps += 1
                    scene_changed = True
        if scene_changed:
            scene_db.save(config, updated_at=time.time())

    return {"steps": filled_steps, "fields": sorted(filled_fields)}
