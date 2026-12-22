"""任务校验与执行计划展开（宏展开、引用检查、占位符检查）。"""

from __future__ import annotations

import re
from typing import Any

from ..commands.catalog import CommandValidationError, normalize_command
from .models import MacroSpec, StepSpec, TaskDefinition

PLACEHOLDER_RE = re.compile(r"\$\{([^}]+)\}")
_ALLOWED_ROOTS = {"inputs", "vars", "steps", "params", "item"}
_CONDITION_OPS = ("==", "!=", ">=", "<=", ">", "<")


def _err(path: str, code: str, message: str) -> dict[str, str]:
    return {"path": path, "code": code, "message": message}


_TRUE_STRINGS = {"true", "1", "yes", "on"}
_FALSE_STRINGS = {"false", "0", "no", "off"}


def _coerce_input_value(spec: Any, name: str, value: Any) -> tuple[Any, str]:
    """按 InputSpec.type 校验并归一化输入值；失败返回错误消息。"""
    kind = spec.type
    if kind == "string":
        if isinstance(value, (dict, list)):
            return value, f"输入 {name} 需要字符串"
        return str(value), ""
    if kind == "number":
        if isinstance(value, bool):
            return value, f"输入 {name} 需要数字"
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                return value, f"输入 {name} 需要数字"
        if not isinstance(value, (int, float)):
            return value, f"输入 {name} 需要数字"
        number = float(value)
        if spec.min is not None and number < spec.min:
            return value, f"输入 {name} 不能小于 {spec.min:g}"
        if spec.max is not None and number > spec.max:
            return value, f"输入 {name} 不能大于 {spec.max:g}"
        return (int(number) if isinstance(value, int) else number), ""
    if kind == "bool":
        if isinstance(value, bool):
            return value, ""
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in _TRUE_STRINGS:
                return True, ""
            if lowered in _FALSE_STRINGS:
                return False, ""
            return value, f"输入 {name} 需要布尔值"
        if isinstance(value, int) and value in (0, 1):
            return bool(value), ""
        return value, f"输入 {name} 需要布尔值"
    if kind == "list":
        if not isinstance(value, (list, tuple)):
            return value, f"输入 {name} 需要数组"
        return list(value), ""
    if kind == "object":
        if not isinstance(value, dict):
            return value, f"输入 {name} 需要对象"
        return dict(value), ""
    return value, ""


def resolve_inputs(
    defn: TaskDefinition,
    provided: dict[str, Any] | None,
    *,
    require_required: bool = True,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """把调用方提供的输入与声明默认值合并为 ${inputs.*} 的取值表。"""
    errors: list[dict[str, str]] = []
    supplied = dict(provided or {})
    for key in supplied:
        if key not in defn.inputs:
            errors.append(_err(f"inputs.{key}", "unknown_input", f"未声明的任务输入: {key}"))
    resolved: dict[str, Any] = {}
    for name, spec in defn.inputs.items():
        if name in supplied and supplied[name] is not None:
            value = supplied[name]
        elif spec.default is not None:
            value = spec.default
        elif spec.required and require_required:
            errors.append(_err(f"inputs.{name}", "missing_input", f"缺少必填输入: {name}"))
            continue
        else:
            resolved[name] = None
            continue
        coerced, message = _coerce_input_value(spec, name, value)
        if message:
            errors.append(_err(f"inputs.{name}", "invalid_input", message))
            continue
        if spec.enum is not None and coerced not in spec.enum:
            errors.append(
                _err(f"inputs.{name}", "invalid_input", f"输入 {name} 必须是 {spec.enum} 之一")
            )
            continue
        resolved[name] = coerced
    return resolved, errors


def _has_placeholder(value: Any) -> bool:
    if isinstance(value, str):
        return bool(PLACEHOLDER_RE.search(value))
    if isinstance(value, list):
        return any(_has_placeholder(item) for item in value)
    if isinstance(value, dict):
        return any(_has_placeholder(item) for item in value.values())
    return False


def _walk_placeholders(value: Any, path: str, sink: list[tuple[str, str]]) -> None:
    if isinstance(value, str):
        for match in PLACEHOLDER_RE.finditer(value):
            sink.append((path, match.group(1).strip()))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _walk_placeholders(item, f"{path}[{index}]", sink)
    elif isinstance(value, dict):
        for key, item in value.items():
            _walk_placeholders(item, f"{path}.{key}", sink)


def _step_use_macro_name(step: StepSpec) -> str | None:
    use = step.use
    if isinstance(use, str) and use.startswith("macro:"):
        return use.split(":", 1)[1].strip()
    if isinstance(use, dict) and use.get("macro"):
        return str(use["macro"]).strip()
    return None


def collect_step_ids(steps: list[StepSpec], prefix: str = "") -> list[str]:
    ids: list[str] = []
    for step in steps:
        full = f"{prefix}{step.id}"
        ids.append(full)
        if step.steps:
            ids.extend(collect_step_ids(step.steps, f"{full}."))
        if step.parallel:
            ids.extend(collect_step_ids(step.parallel, f"{full}."))
        if step.for_each:
            ids.extend(collect_step_ids(step.for_each.steps, f"{full}."))
    return ids


def collect_expanded_step_ids(
    steps: list[StepSpec],
    *,
    macros: dict[str, MacroSpec],
    prefix: str = "",
    stack: tuple[str, ...] = (),
) -> list[str]:
    """收集步骤 ID（含嵌套与宏展开后的 ``<实例id>.<子步骤id>``）。"""
    ids: list[str] = []
    for step in steps:
        full = f"{prefix}{step.id}"
        ids.append(full)
        if step.steps:
            ids.extend(
                collect_expanded_step_ids(step.steps, macros=macros, prefix=f"{full}.", stack=stack)
            )
        if step.parallel:
            ids.extend(
                collect_expanded_step_ids(step.parallel, macros=macros, prefix=f"{full}.", stack=stack)
            )
        if step.for_each:
            ids.extend(
                collect_expanded_step_ids(
                    step.for_each.steps, macros=macros, prefix=f"{full}.", stack=stack
                )
            )
        macro_name = _step_use_macro_name(step)
        if macro_name and macro_name not in stack and len(stack) <= 16:
            macro = macros.get(macro_name)
            if macro is not None:
                ids.extend(
                    collect_expanded_step_ids(
                        macro.steps,
                        macros=macros,
                        prefix=f"{full}.",
                        stack=(*stack, macro_name),
                    )
                )
    return ids


def _validate_condition(expr: str | bool | None, path: str, errors: list[dict[str, str]]) -> None:
    if expr is None or isinstance(expr, bool):
        return
    text = str(expr).strip()
    if not text:
        errors.append(_err(path, "invalid_condition", "when 不能为空"))
        return
    masked = PLACEHOLDER_RE.sub("__ph__", text)
    ops = [op for op in _CONDITION_OPS if op in masked]
    if len(ops) > 1:
        errors.append(
            _err(path, "invalid_condition", "when 只支持单个比较运算（==/!=/>=/<=/>/<）或真值判断")
        )
        return
    if ops:
        left, right = masked.split(ops[0], 1)
        if not left.strip() or not right.strip():
            errors.append(_err(path, "invalid_condition", "when 比较表达式缺少操作数"))


def _validate_use(
    step: StepSpec,
    path: str,
    *,
    defn: TaskDefinition,
    shared_macros: dict[str, MacroSpec],
    session_commands: set[str] | None,
    step_ids: set[str],
    params_names: set[str],
    errors: list[dict[str, str]],
    warnings: list[dict[str, str]],
) -> None:
    use = step.use
    if use is None:
        return
    if isinstance(use, str):
        if use.startswith("macro:"):
            name = use.split(":", 1)[1].strip()
            if not name or (name not in defn.macros and name not in shared_macros):
                errors.append(_err(path, "unknown_macro", f"宏不存在: {name}"))
            return
        if use in defn.commands:
            template = defn.commands[use]
            if not _has_placeholder(template):
                try:
                    normalize_command({**template, "id": use})
                except CommandValidationError as exc:
                    errors.append(_err(path, "invalid_command", f"命令 {use} 无效: {exc.message}"))
            return
        if session_commands is not None and use in session_commands:
            return
        if session_commands is None:
            warnings.append(
                _err(path, "unresolved_reference", f"命令引用 {use} 将在运行时按会话命令库解析")
            )
            return
        errors.append(_err(path, "unknown_command", f"命令引用不存在（会话与任务命令库均未定义）: {use}"))
        return
    if isinstance(use, dict):
        if use.get("macro"):
            name = str(use["macro"]).strip()
            if name not in defn.macros and name not in shared_macros:
                errors.append(_err(path, "unknown_macro", f"宏不存在: {name}"))
            return
        if "kind" in use:
            if not _has_placeholder(use):
                merged = dict(use)
                merged.update(step.with_args)
                try:
                    normalize_command(merged)
                except CommandValidationError as exc:
                    errors.append(_err(path, "invalid_command", exc.message))
            return
        errors.append(_err(path, "invalid_use", "内联 use 必须是 {kind: ...} 或 {macro: ...}"))
        return
    errors.append(_err(path, "invalid_use", "use 必须是字符串或对象"))


def _validate_steps(
    steps: list[StepSpec],
    prefix: str,
    *,
    defn: TaskDefinition,
    shared_macros: dict[str, MacroSpec],
    session_commands: set[str] | None,
    all_step_ids: set[str],
    params_names: set[str],
    errors: list[dict[str, str]],
    warnings: list[dict[str, str]],
) -> None:
    seen: set[str] = set()
    for index, step in enumerate(steps):
        full = f"{prefix}{step.id}"
        path = f"steps[{index}]" if not prefix else f"{full}"
        if full in seen:
            errors.append(_err(path, "duplicate_step_id", f"步骤 ID 重复: {full}"))
            continue
        seen.add(full)
        step_placeholders: list[tuple[str, str]] = []
        actions = [
            step.use is not None,
            step.delay_s is not None,
            step.wait_for is not None,
            step.assert_spec is not None,
            step.steps is not None,
            step.parallel is not None,
            step.for_each is not None,
        ]
        if sum(1 for item in actions if item) != 1:
            errors.append(
                _err(
                    path,
                    "invalid_step",
                    "步骤必须且只能包含一种动作：use / delay_s / wait_for / assert / steps / parallel / for_each",
                )
            )
        _validate_condition(step.when, f"{full}.when", errors)
        for key, value in step.with_args.items():
            _walk_placeholders(value, f"{full}.with.{key}", step_placeholders)
        if step.use is not None:
            _walk_placeholders(step.use, f"{full}.use", step_placeholders)
            _validate_use(
                step,
                f"{full}.use",
                defn=defn,
                shared_macros=shared_macros,
                session_commands=session_commands,
                step_ids=all_step_ids,
                params_names=params_names,
                errors=errors,
                warnings=warnings,
            )
        if step.wait_for is not None:
            _walk_placeholders(step.wait_for.command, f"{full}.wait_for.command", step_placeholders)
            _walk_placeholders(step.wait_for.until.value, f"{full}.wait_for.until.value", step_placeholders)
            if not _has_placeholder(step.wait_for.command):
                try:
                    normalize_command(step.wait_for.command)
                except CommandValidationError as exc:
                    errors.append(_err(f"{full}.wait_for", "invalid_command", exc.message))
        if step.assert_spec is not None:
            spec = step.assert_spec
            _walk_placeholders(spec.model_dump(exclude_none=True), f"{full}.assert", step_placeholders)
            if spec.kind == "pose_near":
                if not spec.target:
                    errors.append(_err(f"{full}.assert", "missing_parameter", "pose_near 需要 target"))
                if spec.position is None:
                    errors.append(
                        _err(f"{full}.assert", "missing_parameter", "pose_near 需要 position（3 元数组）")
                    )
                elif not _has_placeholder(spec.position) and (
                    not isinstance(spec.position, (list, tuple)) or len(spec.position) != 3
                ):
                    errors.append(
                        _err(f"{full}.assert", "missing_parameter", "pose_near 的 position 必须是 3 元数组")
                    )
            elif not spec.command or not spec.field:
                errors.append(
                    _err(f"{full}.assert", "missing_parameter", "field 断言需要 command 与 field")
                )
            elif not _has_placeholder(spec.command):
                try:
                    normalize_command(spec.command)
                except CommandValidationError as exc:
                    errors.append(_err(f"{full}.assert", "invalid_command", exc.message))
        policy = step.on_failure
        if isinstance(policy, str):
            if policy not in {"fail", "continue"}:
                errors.append(
                    _err(
                        f"{full}.on_failure",
                        "invalid_on_failure",
                        "on_failure 支持 fail | continue | {goto: <step_id>}",
                    )
                )
        elif isinstance(policy, dict):
            target = str(policy.get("goto") or "").strip()
            if not target:
                errors.append(
                    _err(
                        f"{full}.on_failure",
                        "invalid_on_failure",
                        "on_failure 支持 fail | continue | {goto: <step_id>}",
                    )
                )
            elif target not in all_step_ids and not any(
                sid.startswith(target + ".") for sid in all_step_ids
            ):
                errors.append(
                    _err(
                        f"{full}.on_failure",
                        "unknown_goto",
                        f"on_failure.goto 目标步骤不存在: {target}",
                    )
                )
        else:
            errors.append(
                _err(
                    f"{full}.on_failure",
                    "invalid_on_failure",
                    "on_failure 支持 fail | continue | {goto: <step_id>}",
                )
            )
        if step.for_each:
            _walk_placeholders(step.for_each.items, f"{full}.for_each.items", step_placeholders)
        _validate_placeholders(
            step_placeholders,
            defn=defn,
            params_names=params_names,
            step_ids=all_step_ids,
            errors=errors,
        )
        if step.steps:
            _validate_steps(
                step.steps, f"{full}.",
                defn=defn, shared_macros=shared_macros, session_commands=session_commands,
                all_step_ids=all_step_ids, params_names=params_names,
                errors=errors, warnings=warnings,
            )
        if step.parallel:
            _validate_steps(
                step.parallel, f"{full}.",
                defn=defn, shared_macros=shared_macros, session_commands=session_commands,
                all_step_ids=all_step_ids, params_names=params_names,
                errors=errors, warnings=warnings,
            )
        if step.for_each:
            _validate_steps(
                step.for_each.steps, f"{full}.",
                defn=defn, shared_macros=shared_macros, session_commands=session_commands,
                all_step_ids=all_step_ids, params_names=params_names,
                errors=errors, warnings=warnings,
            )


def _validate_placeholders(
    placeholders: list[tuple[str, str]],
    *,
    defn: TaskDefinition,
    params_names: set[str],
    step_ids: set[str],
    errors: list[dict[str, str]],
) -> None:
    for path, raw in placeholders:
        parts = raw.split(".")
        root = parts[0]
        if root not in _ALLOWED_ROOTS:
            errors.append(_err(path, "invalid_placeholder", f"不支持的占位符根: ${{{raw}}}"))
            continue
        if root == "inputs" and (len(parts) < 2 or parts[1] not in defn.inputs):
            errors.append(_err(path, "unknown_input", f"未声明的任务输入: ${{{raw}}}"))
        elif root == "vars" and (len(parts) < 2 or parts[1] not in defn.vars):
            errors.append(_err(path, "unknown_var", f"未声明的任务变量: ${{{raw}}}"))
        elif root == "params" and (len(parts) < 2 or parts[1] not in params_names):
            errors.append(
                _err(path, "unknown_param", f"宏参数未声明（或不在宏内）: ${{{raw}}}")
            )
        elif root == "steps":
            rest = ".".join(parts[1:])
            if not any(rest == sid or rest.startswith(sid + ".") for sid in step_ids):
                errors.append(_err(path, "unknown_step_ref", f"步骤结果引用不存在: ${{{raw}}}"))


def _find_macro_cycles(
    macros: dict[str, MacroSpec],
    shared_macros: dict[str, MacroSpec],
    errors: list[dict[str, str]],
) -> None:
    def names_in(steps: list[StepSpec]) -> set[str]:
        found: set[str] = set()
        for step in steps:
            name = _step_use_macro_name(step)
            if name:
                found.add(name)
            for children in (step.steps, step.parallel, step.for_each.steps if step.for_each else None):
                if children:
                    found |= names_in(children)
        return found

    combined = {**shared_macros, **macros}
    graph = {name: names_in(spec.steps) & set(combined) for name, spec in combined.items()}
    state: dict[str, int] = {}

    def visit(name: str, trail: list[str]) -> None:
        marker = state.get(name, 0)
        if marker == 1:
            errors.append(
                _err("macros", "macro_cycle", f"宏存在循环引用: {' -> '.join([*trail, name])}")
            )
            return
        if marker == 2:
            return
        state[name] = 1
        for child in graph.get(name, set()):
            visit(child, [*trail, name])
        state[name] = 2

    for name in combined:
        visit(name, [])


def validate_task(
    defn: TaskDefinition,
    *,
    session_commands: set[str] | None = None,
    shared_macros: dict[str, MacroSpec] | None = None,
    session_exists: bool | None = None,
    inputs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """对任务定义做结构+引用校验；返回 ``{valid, errors, warnings}``。

    ``session_commands=None`` 表示会话命令库未知（仅做任务内校验，不因引用会话命令报错）。
    ``inputs`` 给出时同时校验输入值（未给出时只校验默认值/类型声明，不强制 required）。
    """
    shared = shared_macros or {}
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    placeholders: list[tuple[str, str]] = []

    resolved_inputs, input_errors = resolve_inputs(
        defn, inputs, require_required=inputs is not None
    )
    errors.extend(input_errors)

    if session_exists is False:
        errors.append(
            _err("session.id", "unknown_session", f"会话不存在: {defn.session.id}")
        )
    for name, template in defn.commands.items():
        if not isinstance(template, dict):
            errors.append(_err(f"commands.{name}", "invalid_command", "命令定义必须是对象"))
            continue
        if not _has_placeholder(template):
            try:
                normalize_command({**template, "id": name})
            except CommandValidationError as exc:
                errors.append(_err(f"commands.{name}", "invalid_command", f"{exc.message}"))

    all_step_ids = set(
        collect_expanded_step_ids(defn.steps, macros={**shared, **defn.macros})
    )
    for macro in defn.macros.values():
        all_step_ids |= set(collect_step_ids(macro.steps))
    for macro in shared.values():
        if macro is not None:
            all_step_ids |= set(collect_step_ids(macro.steps))

    _validate_steps(
        defn.steps, "",
        defn=defn, shared_macros=shared, session_commands=session_commands,
        all_step_ids=all_step_ids, params_names=set(),
        errors=errors, warnings=warnings,
    )
    for name, macro in defn.macros.items():
        _validate_steps(
            macro.steps, f"macros.{name}.",
            defn=defn, shared_macros=shared, session_commands=session_commands,
            all_step_ids=all_step_ids, params_names=set(macro.params),
            errors=errors, warnings=warnings,
        )
    for name, macro in shared.items():
        if name in defn.macros:
            continue
        _validate_steps(
            macro.steps, f"shared_macros.{name}.",
            defn=defn, shared_macros=shared, session_commands=session_commands,
            all_step_ids=all_step_ids, params_names=set(macro.params),
            errors=errors, warnings=warnings,
        )
    for var_name, value in defn.vars.items():
        _walk_placeholders(value, f"vars.{var_name}", placeholders)

    verify_ids: set[str] = set()
    for index, verify in enumerate(defn.verify):
        if verify.id in verify_ids:
            errors.append(_err(f"verify[{index}]", "duplicate_verify_id", f"verify.id 重复: {verify.id}"))
        verify_ids.add(verify.id)
        _walk_placeholders(verify.command, f"verify[{index}].command", placeholders)
        if not _has_placeholder(verify.command):
            try:
                normalize_command(verify.command)
            except CommandValidationError as exc:
                errors.append(_err(f"verify[{index}]", "invalid_command", exc.message))
        _walk_placeholders(verify.until.value, f"verify[{index}].until.value", placeholders)

    _walk_placeholders(defn.commands, "commands", placeholders)
    _validate_placeholders(
        placeholders, defn=defn, params_names=set(), step_ids=all_step_ids, errors=errors
    )

    _find_macro_cycles(defn.macros, shared, errors)
    for index, artifact in enumerate(defn.artifacts):
        if not isinstance(artifact, dict) or not artifact.get("from_step"):
            errors.append(
                _err(f"artifacts[{index}]", "invalid_artifact", "artifact 需要 from_step")
            )
        else:
            from_step = str(artifact.get("from_step"))
            if from_step not in all_step_ids and not any(
                sid.startswith(from_step + ".") for sid in all_step_ids
            ) and "${" not in from_step:
                errors.append(
                    _err(
                        f"artifacts[{index}].from_step",
                        "unknown_step_ref",
                        f"artifact 引用的步骤不存在: {from_step}",
                    )
                )
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "inputs": resolved_inputs,
    }


def build_plan(
    defn: TaskDefinition,
    shared_macros: dict[str, MacroSpec] | None = None,
) -> list[dict[str, Any]]:
    """展开宏后的步骤树（供网页预览与编排系统转换），不执行任何动作。"""
    shared = shared_macros or {}
    macros = {**shared, **defn.macros}

    def expand(step: StepSpec, prefix: str, stack: tuple[str, ...]) -> dict[str, Any]:
        node_id = f"{prefix}{step.id}"
        node: dict[str, Any] = {
            "id": node_id,
            "name": step.name,
            "when": step.when,
            "timeout_s": step.timeout_s,
            "on_failure": step.on_failure,
        }
        if step.retry is not None:
            node["retry"] = step.retry.model_dump()
        if step.delay_s is not None:
            node["type"] = "delay"
            node["delay_s"] = step.delay_s
        elif step.wait_for is not None:
            node["type"] = "wait_for"
            node["wait_for"] = step.wait_for.model_dump()
        elif step.assert_spec is not None:
            node["type"] = "assert"
            node["assert"] = step.assert_spec.model_dump(exclude_none=True)
        elif step.steps is not None:
            node["type"] = "group"
            node["children"] = [expand(child, f"{node_id}.", stack) for child in step.steps]
        elif step.parallel is not None:
            node["type"] = "parallel"
            node["children"] = [expand(child, f"{node_id}.", stack) for child in step.parallel]
        elif step.for_each is not None:
            node["type"] = "for_each"
            node["for_each"] = {
                "items": step.for_each.items,
                "as": step.for_each.as_,
            }
            node["children"] = [
                expand(child, f"{node_id}.", stack) for child in step.for_each.steps
            ]
        else:
            node["type"] = "command"
            use = step.use
            if isinstance(use, str) and use.startswith("macro:"):
                name = use.split(":", 1)[1].strip()
                node["type"] = "macro"
                node["ref"] = name
                node["with"] = step.with_args
                node["children"] = _expand_macro(name, node_id + ".", stack)
            elif isinstance(use, dict) and use.get("macro"):
                name = str(use["macro"]).strip()
                node["type"] = "macro"
                node["ref"] = name
                node["with"] = {**(use.get("with") or {}), **step.with_args}
                node["children"] = _expand_macro(name, node_id + ".", stack)
            elif isinstance(use, dict):
                node["kind"] = use.get("kind")
                node["target"] = use.get("target", "")
                node["with"] = step.with_args
            else:
                ref = str(use or "")
                node["ref"] = ref
                template = defn.commands.get(ref)
                if template is None:
                    node["source"] = "session"
                else:
                    node["source"] = "task"
                    node["kind"] = template.get("kind")
                    node["target"] = template.get("target", "")
                node["with"] = step.with_args
        return node

    def _expand_macro(name: str, prefix: str, stack: tuple[str, ...]) -> list[dict[str, Any]]:
        if name in stack or len(stack) > 16:
            return []
        macro = macros.get(name)
        if macro is None:
            return []
        return [expand(child, prefix, (*stack, name)) for child in macro.steps]

    return [expand(step, "", ()) for step in defn.steps]
