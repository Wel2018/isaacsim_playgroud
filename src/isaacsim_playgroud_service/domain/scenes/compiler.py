"""把场景操作指令编译为既有 ``isaacsim-task/v1`` 任务定义与底层原子命令。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

import yaml

from ..commands.catalog import CommandValidationError, get_catalog, normalize_command
from ..tasks.loader import task_loader
from .models import (
    AtomicOpSpec,
    InstructionModel,
    InstructionStep,
    ResourceModel,
    ResourceTypesResponse,
    SceneConfigPayload,
)
from .resource_types import AXIS_DELTAS, type_by_id

_PLACEHOLDER = re.compile(r"\$\{([^{}]+)\}")
_NUMERIC_TEXT = re.compile(r"^[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$")


class CompileError(Exception):
    """编译期可定位的错误（携带稳定 code 与 JSON 路径）。"""

    def __init__(self, code: str, message: str, path: str = "$") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "path": self.path}


@dataclass
class CompiledInstruction:
    task_id: str
    session_id: str
    yaml: str
    commands: list[dict[str, Any]]
    plan: list[dict[str, Any]]
    inputs: dict[str, Any]
    errors: list[dict[str, str]]
    warnings: list[dict[str, str]]

    @property
    def valid(self) -> bool:
        return not self.errors


def _stringify(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        return yaml.safe_dump(value, allow_unicode=True, default_flow_style=True).strip()
    return str(value)


def _parse_number(value: Any, path: str, param_label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CompileError(
            "invalid_parameter", f"{param_label} 必须是数字：{value!r}", path
        )
    number = float(value)
    if not math.isfinite(number):
        raise CompileError("invalid_parameter", f"{param_label} 必须是有限数值", path)
    return number


def _validate_params(
    op: AtomicOpSpec,
    step: InstructionStep,
    path: str,
) -> dict[str, Any]:
    declared = {param.id: param for param in op.params}
    unknown = sorted(set(step.params) - set(declared))
    if unknown:
        raise CompileError(
            "invalid_parameter", f"未声明的参数：{', '.join(unknown)}", f"{path}.params"
        )
    resolved: dict[str, Any] = {}
    for param in op.params:
        param_path = f"{path}.params.{param.id}"
        value = step.params.get(param.id, param.default)
        if value is None:
            if param.required:
                raise CompileError(
                    "invalid_parameter", f"缺少必填参数 {param.label or param.id}", param_path
                )
            resolved[param.id] = param.default
            continue
        if param.type == "number":
            number = _parse_number(value, param_path, param.label or param.id)
            if param.min is not None and number < param.min:
                raise CompileError(
                    "invalid_parameter",
                    f"{param.label or param.id} 不能小于 {param.min}",
                    param_path,
                )
            if param.max is not None and number > param.max:
                raise CompileError(
                    "invalid_parameter",
                    f"{param.label or param.id} 不能大于 {param.max}",
                    param_path,
                )
            resolved[param.id] = number
        elif param.type == "string":
            resolved[param.id] = str(value)
        elif param.type == "bool":
            if not isinstance(value, bool):
                raise CompileError(
                    "invalid_parameter", f"{param.label or param.id} 必须是布尔值", param_path
                )
            resolved[param.id] = value
        elif param.type == "enum":
            if value not in param.enum:
                raise CompileError(
                    "invalid_parameter",
                    f"{param.label or param.id} 必须是 {param.enum} 之一：{value!r}",
                    param_path,
                )
            resolved[param.id] = value
        elif param.type == "resource":
            # 引用合法性在 _resolve_placeholder 中结合场景 watch 资源校验。
            resolved[param.id] = str(value)
    return resolved


def _resolve_placeholder(
    expr: str,
    *,
    resource: ResourceModel,
    params: dict[str, Any],
    resources: dict[str, ResourceModel],
    path: str,
) -> Any:
    expr = expr.strip()
    if expr == "resource.id":
        return resource.id
    if expr == "resource.prim_path":
        return resource.prim_path
    if expr.startswith("params."):
        name = expr[len("params."):]
        if name not in params:
            raise CompileError(
                "unresolved_placeholder", f"参数 {name} 未定义", path
            )
        return params[name]
    if expr.startswith("resources.") and expr.endswith(".prim_path"):
        name = expr[len("resources."): -len(".prim_path")]
        target = resources.get(name)
        if target is None:
            raise CompileError(
                "unknown_resource", f"引用了不存在的 watch 资源：{name}", path
            )
        return target.prim_path
    if expr == "axis.delta":
        axis = str(params.get("axis") or "")
        if axis not in AXIS_DELTAS:
            raise CompileError(
                "unresolved_placeholder", f"未知方向：{axis!r}", path
            )
        return list(AXIS_DELTAS[axis])
    if expr == "axis.distance_delta":
        axis = str(params.get("axis") or "")
        if axis not in AXIS_DELTAS:
            raise CompileError(
                "unresolved_placeholder", f"未知方向：{axis!r}", path
            )
        distance = _parse_number(params.get("distance", 0.0), path, "distance")
        return [round(component * distance, 6) for component in AXIS_DELTAS[axis]]
    raise CompileError("unresolved_placeholder", f"无法解析占位符 ${{{expr}}}", path)


def _resolve_template(
    value: Any,
    *,
    resource: ResourceModel,
    params: dict[str, Any],
    resources: dict[str, ResourceModel],
    path: str,
) -> Any:
    if isinstance(value, dict):
        return {
            key: _resolve_template(
                item, resource=resource, params=params, resources=resources,
                path=f"{path}.{key}",
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            _resolve_template(
                item, resource=resource, params=params, resources=resources,
                path=f"{path}[{index}]",
            )
            for index, item in enumerate(value)
        ]
    if not isinstance(value, str):
        return value
    full = _PLACEHOLDER.fullmatch(value)
    if full:
        return _resolve_placeholder(
            full.group(1), resource=resource, params=params, resources=resources, path=path
        )
    if "${" not in value:
        return value

    def replace(match: re.Match[str]) -> str:
        resolved = _resolve_placeholder(
            match.group(1), resource=resource, params=params, resources=resources, path=path
        )
        return _stringify(resolved)

    text = _PLACEHOLDER.sub(replace, value)
    if _NUMERIC_TEXT.fullmatch(text.strip()):
        return float(text)
    return text


def _validate_resource_refs(
    op: AtomicOpSpec,
    params: dict[str, Any],
    resources: dict[str, ResourceModel],
    path: str,
) -> None:
    for param in op.params:
        if param.type != "resource":
            continue
        value = params.get(param.id)
        if value in (None, ""):
            if param.required:
                raise CompileError(
                    "invalid_parameter",
                    f"缺少必填目标资源 {param.label or param.id}",
                    f"{path}.params.{param.id}",
                )
            continue
        target = resources.get(str(value))
        if target is None:
            raise CompileError(
                "unknown_resource",
                f"引用了不存在的 watch 资源：{value}",
                f"{path}.params.{param.id}",
            )
        if param.resource_type and target.type != param.resource_type:
            raise CompileError(
                "invalid_parameter",
                f"{value} 类型为 {target.type}，需要 {param.resource_type}",
                f"{path}.params.{param.id}",
            )


def compile_instruction(
    scene: SceneConfigPayload,
    instruction: InstructionModel,
    types: ResourceTypesResponse,
    *,
    session_id: str,
) -> CompiledInstruction:
    """编译一条操作指令；返回 YAML、底层原子命令与任务校验结果。"""
    task_id = f"scene.{scene.id or 'unknown'}.{instruction.id}"
    resources = {item.id: item for item in scene.resources}
    commands: list[dict[str, Any]] = []

    if not instruction.steps:
        raise CompileError("empty_instruction", "指令至少需要一条步骤", "steps")

    for index, step in enumerate(instruction.steps):
        path = f"steps[{index}]"
        resource = resources.get(step.resource)
        if resource is None:
            raise CompileError(
                "unknown_resource", f"引用了不存在的 watch 资源：{step.resource}", path
            )
        spec = type_by_id(types, resource.type)
        if spec is None:
            raise CompileError(
                "unknown_resource_type", f"未定义的资源类型：{resource.type}", path
            )
        op = spec.op(step.op)
        if op is not None:
            # 路径一：资源类型语义层业务原子命令（L1）。每个 watch 资源默认支持所属
            # 类型的全部业务原子操作，不再按 resource.ops 赋能名单做限制。
            params = _validate_params(op, step, path)
            _validate_resource_refs(op, params, resources, path)
            raw_command = _resolve_template(
                op.command, resource=resource, params=params, resources=resources,
                path=f"{path}.command",
            )
            if not isinstance(raw_command, dict):
                raise CompileError("invalid_command", "操作命令模板必须生成对象", path)
            command = dict(raw_command)
        else:
            # 路径二：步骤直接选择底层原子命令 kind（L2 全集）。参数由网页按命令
            # 字段声明生成，这里整体作为 params 透传，normalize_command 负责按 kind
            # 做类型/范围/向量等特化校验；target 自动绑定当前 watch 资源。
            direct_spec = get_catalog().by_kind.get(step.op)
            if direct_spec is None:
                raise CompileError(
                    "unknown_op",
                    f"资源类型 {resource.type} 不存在操作 {step.op}，且不是已知原子命令 kind",
                    path,
                )
            command = {
                "kind": direct_spec.kind,
                "target": resource.id,
                "params": dict(step.params or {}),
            }
        if step.duration is not None:
            command["duration"] = step.duration
        if step.timeout_s is not None:
            command["timeout_s"] = step.timeout_s
        try:
            normalized = normalize_command(command)
        except CommandValidationError as exc:
            raise CompileError(
                exc.code, f"操作 {step.op} 生成的命令无效：{exc.message}", path
            ) from exc
        commands.append(normalized)

    step_dicts: list[dict[str, Any]] = []
    for step, command in zip(instruction.steps, commands):
        item: dict[str, Any] = {"id": step.id, "use": command}
        if step.name:
            item["name"] = step.name
        if step.timeout_s is not None:
            item["timeout_s"] = step.timeout_s
        if step.retry is not None:
            item["retry"] = step.retry.model_dump()
        step_dicts.append(item)

    definition: dict[str, Any] = {
        "schema": "isaacsim-task/v1",
        "id": task_id,
        "name": instruction.name or instruction.id,
        "description": instruction.description or f"由场景 {scene.id} 的操作指令 {instruction.id} 生成",
        "session": {"id": session_id, "ensure_running": False},
        "steps": step_dicts,
    }
    text = yaml.safe_dump(definition, allow_unicode=True, sort_keys=False)
    evaluation = task_loader.validate_yaml(text, session_id=None)
    return CompiledInstruction(
        task_id=task_id,
        session_id=session_id,
        yaml=text,
        commands=commands,
        plan=evaluation["plan"],
        inputs=evaluation["inputs"],
        errors=list(evaluation["errors"]),
        warnings=list(evaluation["warnings"]),
    )
