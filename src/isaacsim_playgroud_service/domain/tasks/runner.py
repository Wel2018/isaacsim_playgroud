"""任务运行器：按 ``tasks/*.yaml`` 执行步骤序列、控制流、断言与校验。

设计要点（见设计文档第 3 节）：
- 每次运行 ``TaskRunner.start()`` 生成 ``run_<时间戳>_<随机>``；同一会话同一时刻只允许一个活动运行；
- 每个命令步骤经 :class:`CommandService` 提交作业并等待终态，结果写入 ``${steps.<id>.result}``；
- 支持 ``when`` / ``delay_s`` / ``wait_for`` / ``assert`` / ``retry`` / ``on_failure``（fail|continue|goto）/
  ``steps`` / ``parallel`` / ``for_each`` / 宏 / ``verify`` / ``artifacts``；
- 运行快照落盘 ``data/task_runs/<run_id>.json``，事件追加 ``data/logs/tasks/<run_id>.jsonl``，
  并经事件总线 ``tasks`` 主题广播。
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from ...config import logs_dir, task_runs_dir
from ..commands import command_service
from ..commands.catalog import CommandValidationError, get_catalog, normalize_command
from ..event_log import emit_event
from ..events import bus
from ..lifecycle import _launch_runtime
from ..models import TERMINAL_JOB_STATUSES, CommandJob
from ..store import state
from .loader import LoadedTask, TaskLoader, task_loader
from .models import (
    MacroSpec,
    StepSpec,
    TaskDefinition,
    TaskRun,
    TaskRunRequest,
    TaskStepState,
    WaitUntilSpec,
)
from .planner import PLACEHOLDER_RE, build_plan, collect_step_ids

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_FULL_PLACEHOLDER = re.compile(r"^\s*\$\{([^}]+)\}\s*$")
_LOOP_INDEX_RE = re.compile(r"\[\d+\]\.")
_COND_RE = re.compile(r"^\s*(.+?)\s*(==|!=|>=|<=|>|<)\s*(.+?)\s*$")
_TERMINAL_RUN_STATUSES = frozenset({"succeeded", "failed", "canceled", "timed_out"})
_ACTIVE_RUN_STATUSES = frozenset({"queued", "running"})

_UNSET = object()
_MISSING = object()


# ---------------------------------------------------------------------------
# 异常与模板求值
# ---------------------------------------------------------------------------


class StepFailure(Exception):
    """步骤失败（可携带重试/失败策略所需的状态与错误结构）。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: str = "failed",
        job_id: str | None = None,
        detail: Any = None,
        retryable: bool = True,
        step_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status if status in {"failed", "timed_out", "canceled"} else "failed"
        self.job_id = job_id
        self.detail = detail
        self.retryable = retryable
        self.step_id = step_id

    def error(self) -> dict[str, Any]:
        data: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.step_id:
            data["step_id"] = self.step_id
        if self.job_id:
            data["job_id"] = self.job_id
        if self.detail is not None:
            data["detail"] = self.detail
        return data


class StepCanceled(Exception):
    """任务被取消：立即停止后续步骤。"""


class StepGoto(Exception):
    """on_failure: {goto: <step_id>} 触发的跳转信号。"""

    def __init__(self, target: str) -> None:
        super().__init__(target)
        self.target = target


class _RunAbort(Exception):
    """运行级中止（会话启动失败/超时、reset 失败等），不归属某个步骤。"""

    def __init__(self, status: str, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class TemplateError(Exception):
    def __init__(self, message: str, code: str = "unresolved_placeholder") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _Ctx:
    """模板变量上下文：inputs / vars / 步骤结果 / 宏参数 / for_each 项。"""

    __slots__ = ("inputs", "vars", "steps", "params", "item", "item_index")

    def __init__(
        self,
        inputs: dict[str, Any] | None = None,
        vars: dict[str, Any] | None = None,
        steps: dict[str, dict[str, Any]] | None = None,
        params: dict[str, Any] | None = None,
        item: Any = _UNSET,
        item_index: int | None = None,
    ) -> None:
        self.inputs = inputs if inputs is not None else {}
        self.vars = vars if vars is not None else {}
        self.steps = steps if steps is not None else {}
        self.params = params
        self.item = item
        self.item_index = item_index

    def child(
        self,
        *,
        params: dict[str, Any] | None | object = _UNSET,
        item: Any = _UNSET,
        item_index: Any = _UNSET,
    ) -> _Ctx:
        return _Ctx(
            self.inputs,
            self.vars,
            self.steps,
            self.params if params is _UNSET else params,  # type: ignore[arg-type]
            self.item if item is _UNSET else item,
            self.item_index if item_index is _UNSET else item_index,  # type: ignore[arg-type]
        )


def _axis_index(part: str, length: int) -> int | None:
    if length == 3 and part in {"x", "y", "z"}:
        return {"x": 0, "y": 1, "z": 2}[part]
    if length == 4 and part in {"x", "y", "z", "w"}:
        return {"x": 0, "y": 1, "z": 2, "w": 3}[part]
    if part.isdigit():
        index = int(part)
        if 0 <= index < length:
            return index
    return None


def _navigate(base: Any, parts: list[str], *, raw: str) -> Any:
    current = base
    for part in parts:
        if isinstance(current, dict):
            if part not in current:
                raise TemplateError(f"占位符无法解析: ${{{raw}}}（缺少字段 {part}）")
            current = current[part]
        elif isinstance(current, (list, tuple)):
            index = _axis_index(part, len(current))
            if index is None:
                raise TemplateError(f"占位符无法解析: ${{{raw}}}（索引 {part} 无效）")
            current = current[index]
        else:
            raise TemplateError(f"占位符无法解析: ${{{raw}}}（无法访问 {part}）")
    return current


def _get_field(obj: Any, path: str) -> Any:
    if not path:
        return obj
    try:
        return _navigate(obj, path.split("."), raw=path)
    except TemplateError:
        return _MISSING


def _resolve_expr(expression: str, ctx: _Ctx) -> Any:
    expr = expression.strip()
    if not expr:
        raise TemplateError("空的占位符", "invalid_placeholder")
    parts = expr.split(".")
    root = parts[0]
    if root == "inputs":
        return _navigate(ctx.inputs, parts[1:], raw=expr) if len(parts) > 1 else ctx.inputs
    if root == "vars":
        return _navigate(ctx.vars, parts[1:], raw=expr) if len(parts) > 1 else ctx.vars
    if root == "params":
        if ctx.params is None:
            raise TemplateError(f"宏参数不可用: ${{{expr}}}", "unknown_param")
        return _navigate(ctx.params, parts[1:], raw=expr) if len(parts) > 1 else ctx.params
    if root == "item":
        if ctx.item is _UNSET:
            raise TemplateError(f"for_each 变量不可用: ${{{expr}}}", "unknown_variable")
        return _navigate(ctx.item, parts[1:], raw=expr) if len(parts) > 1 else ctx.item
    if root == "steps":
        rest_all = expr[len("steps") :].lstrip(".")
        best: str | None = None
        for key in ctx.steps:
            if rest_all == key or rest_all.startswith(key + "."):
                if best is None or len(key) > len(best):
                    best = key
        if best is None:
            raise TemplateError(f"步骤结果引用不可用: ${{{expr}}}")
        entry = ctx.steps[best]
        if rest_all == best:
            return entry
        rest = rest_all[len(best) :].lstrip(".").split(".")
        return _navigate(entry, rest, raw=expr)
    raise TemplateError(f"不支持的占位符: ${{{expr}}}", "invalid_placeholder")


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return repr(value)
    return json.dumps(value, ensure_ascii=False)


def substitute(value: Any, ctx: _Ctx) -> Any:
    """递归替换模板占位符；独占整个标量的占位符保留原始类型。"""
    if isinstance(value, str):
        full = _FULL_PLACEHOLDER.match(value)
        if full:
            return _resolve_expr(full.group(1), ctx)
        if "${" not in value:
            return value
        return PLACEHOLDER_RE.sub(lambda m: _stringify(_resolve_expr(m.group(1), ctx)), value)
    if isinstance(value, list):
        return [substitute(item, ctx) for item in value]
    if isinstance(value, dict):
        return {key: substitute(item, ctx) for key, item in value.items()}
    return value


def _parse_operand(text: str, ctx: _Ctx) -> Any:
    stripped = text.strip()
    full = _FULL_PLACEHOLDER.match(stripped)
    if full:
        return _resolve_expr(full.group(1), ctx)
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in {"'", '"'}:
        return stripped[1:-1]
    lowered = stripped.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if lowered in {"null", "none"}:
        return None
    if re.fullmatch(r"[+-]?\d+", stripped):
        return int(stripped)
    if re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?", stripped):
        try:
            return float(stripped)
        except ValueError:
            pass
    if lowered == "[]":
        return []
    if stripped.startswith("[") and stripped.endswith("]"):
        try:
            return json.loads(stripped)
        except ValueError:
            inner = stripped[1:-1].strip()
            return [] if not inner else [part.strip() for part in inner.split(",")]
    return stripped


def _to_float(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("bool is not numeric")
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("non-finite")
        return number
    if isinstance(value, str):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("non-finite")
        return number
    raise ValueError("not numeric")


def _equal(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return isinstance(actual, bool) and isinstance(expected, bool) and actual == expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return abs(float(actual) - float(expected)) <= 1e-9
    if isinstance(actual, (list, tuple)) and isinstance(expected, (list, tuple)):
        return len(actual) == len(expected) and all(
            _equal(left, right) for left, right in zip(actual, expected)
        )
    return actual == expected


def _near(actual: Any, expected: Any, tolerance: float) -> bool:
    if actual is _MISSING or expected is _MISSING:
        return False
    if isinstance(actual, (list, tuple)) and isinstance(expected, (list, tuple)):
        if len(actual) != len(expected):
            return False
        try:
            distance = math.sqrt(
                sum((_to_float(a) - _to_float(b)) ** 2 for a, b in zip(actual, expected))
            )
        except (TypeError, ValueError):
            return False
        return distance <= tolerance
    try:
        return abs(_to_float(actual) - _to_float(expected)) <= tolerance
    except (TypeError, ValueError):
        return False


def _in_range(value: Any, low: Any, high: Any) -> bool:
    try:
        number = _to_float(value)
        return _to_float(low) <= number <= _to_float(high)
    except (TypeError, ValueError):
        return False


def compare_values(op: str, actual: Any, expected: Any, tolerance: float = 0.01) -> bool:
    """受限比较：eq/ne/gt/ge/lt/le/between/near；类型不符返回 False。"""
    if actual is _MISSING:
        return False
    if op == "eq":
        return _equal(actual, expected)
    if op == "ne":
        return not _equal(actual, expected)
    if op == "near":
        return _near(actual, expected, tolerance)
    if op == "between":
        if not isinstance(expected, (list, tuple)) or len(expected) != 2:
            return False
        low, high = expected
        if isinstance(low, (list, tuple)) and isinstance(high, (list, tuple)):
            if not isinstance(actual, (list, tuple)) or len(actual) != len(low) or len(low) != len(high):
                return False
            return all(_in_range(a, lo, hi) for a, lo, hi in zip(actual, low, high))
        if isinstance(actual, (list, tuple)):
            return all(_in_range(a, low, high) for a in actual)
        return _in_range(actual, low, high)
    try:
        left = _to_float(actual)
        right = _to_float(expected)
    except (TypeError, ValueError):
        return False
    if op == "gt":
        return left > right
    if op == "ge":
        return left >= right
    if op == "lt":
        return left < right
    if op == "le":
        return left <= right
    return False


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None or value is _MISSING:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "on", "y"}
    if isinstance(value, (list, tuple, dict)):
        return bool(value)
    return bool(value)


def evaluate_condition(expr: str | bool | None, ctx: _Ctx) -> bool:
    """求值受限 ``when`` 表达式（真值或单个比较运算，不支持任意 Python）。"""
    if expr is None:
        return True
    if isinstance(expr, bool):
        return expr
    text = str(expr).strip()
    if not text:
        return True
    match = _COND_RE.match(text)
    if match:
        left_raw, op, right_raw = match.group(1), match.group(2), match.group(3)
        left = _parse_operand(left_raw, ctx)
        right = _parse_operand(right_raw, ctx)
        return compare_values(op, left, right)
    full = _FULL_PLACEHOLDER.match(text)
    if full:
        return _truthy(_resolve_expr(full.group(1), ctx))
    return _truthy(_parse_operand(text, ctx))


def _merge_overrides(template: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """把 with/inputs 覆盖到命令模板：params 浅合并，其余顶层字段直接覆盖。"""
    merged = dict(template)
    for key, value in overrides.items():
        if key == "params" and isinstance(value, dict) and isinstance(merged.get("params"), dict):
            merged["params"] = {**merged["params"], **value}
        else:
            merged[key] = value
    for key in ("target", "position", "orientation", "duration", "height", "value"):
        if key in merged and merged[key] is None and key in overrides:
            merged[key] = overrides[key]
    return merged


# ---------------------------------------------------------------------------
# 运行器
# ---------------------------------------------------------------------------


class _Execution:
    """一次运行内共享的执行上下文（供各步骤/线程使用）。"""

    def __init__(
        self,
        runner: TaskRunner,
        run: TaskRun,
        defn: TaskDefinition,
        ctx: _Ctx,
        cancel_event: threading.Event,
        deadline: float,
    ) -> None:
        self.runner = runner
        self.run = run
        self.defn = defn
        self.ctx = ctx
        self.cancel_event = cancel_event
        self.deadline = deadline
        self.session_id = run.session_id
        self.lock = runner._state_lock(run.run_id)
        self.shared_macros: dict[str, MacroSpec] = {}

    def child_ctx(self, *, params: Any = _UNSET, item: Any = _UNSET, item_index: Any = _UNSET) -> _Ctx:
        return self.ctx.child(params=params, item=item, item_index=item_index)


class TaskRunner:
    """任务执行管理器（进程内单例）。"""

    HISTORY_LIMIT = 200

    def __init__(self, loader: TaskLoader | None = None) -> None:
        self._loader = loader or task_loader
        self._lock = threading.RLock()
        self._runs: dict[str, TaskRun] = {}
        self._order: list[str] = []
        self._active: dict[str, str] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._state_locks: dict[str, threading.RLock] = {}
        self._history_loaded = False

    # ------------------------------------------------------------------
    # 公共入口
    # ------------------------------------------------------------------
    def start(self, task_id: str, request: TaskRunRequest | None = None) -> TaskRun:
        req = request or TaskRunRequest()
        loaded = self._loader.get(task_id)[0]
        defn = loaded.definition
        if defn is None:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "task_invalid",
                    "message": f"任务 {task_id} 定义无效",
                    "errors": loaded.schema_errors,
                },
            )
        session_id = req.session_id or defn.session.id
        if not req.dry_run:
            try:
                state.get(session_id)
            except HTTPException as exc:
                raise HTTPException(
                    status_code=404,
                    detail={"code": "unknown_session", "message": f"未知会话: {session_id}"},
                ) from exc
        evaluation = self._loader.evaluate(defn, inputs=req.inputs, session_id=session_id)
        if not evaluation["valid"]:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "task_invalid",
                    "message": f"任务 {task_id} 校验失败",
                    "errors": evaluation["errors"],
                    "warnings": evaluation["warnings"],
                },
            )
        plan = evaluation["plan"]
        resolved_inputs = evaluation["inputs"]
        now = time.time()
        run_id = f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        run = TaskRun(
            run_id=run_id,
            task_id=defn.id,
            task_name=defn.name or defn.id,
            session_id=session_id,
            inputs=resolved_inputs,
            status="queued",
            created_at=now,
            plan=plan,
            source=dict(req.source or {}),
        )
        with self._lock:
            self._ensure_history_locked()
            active_id = self._active.get(session_id)
            active_run = self._runs.get(active_id) if active_id else None
            if active_run is not None and active_run.status in _ACTIVE_RUN_STATUSES:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "TASK_ALREADY_RUNNING",
                        "message": f"会话 {session_id} 已有运行中的任务: {active_id}",
                        "run_id": active_id,
                    },
                )
            self._runs[run_id] = run
            self._order.append(run_id)
            self._state_locks[run_id] = threading.RLock()
            if req.dry_run:
                pass
            else:
                self._active[session_id] = run_id
                self._cancel_events[run_id] = threading.Event()
        self._emit(run, "task.queued", f"任务入队：{run.task_name}", level="info", data={"run_id": run_id})
        self._persist(run)
        if req.dry_run:
            with self._lock:
                run.status = "succeeded"
                run.started_at = now
                run.finished_at = now
                run.progress = 1.0
                run.outputs = {"plan": plan, "inputs": resolved_inputs}
                self._persist(run)
            self._emit(
                run,
                "task.finished",
                f"dry-run 计划生成完成：{run.task_name}",
                level="info",
                data={"dry_run": True, "plan": plan},
            )
            return run.model_copy(deep=True)

        seed_steps: dict[str, dict[str, Any]] = {}
        start_step = req.from_step
        if start_step:
            self._validate_from_step(defn, start_step)
        thread = threading.Thread(
            target=self._run_thread,
            args=(run_id, defn, resolved_inputs, start_step, seed_steps),
            name=f"task-run-{run_id}",
            daemon=True,
        )
        with self._lock:
            self._threads[run_id] = thread
        thread.start()
        return self.get_run(run_id)

    def retry(
        self,
        run_id: str,
        *,
        from_step: str | None = None,
        wait: bool = False,
        timeout: float | None = None,
    ) -> TaskRun:
        old = self.get_run(run_id)
        loaded, _summary = self._loader.get(old.task_id)
        defn = loaded.definition
        if defn is None:
            raise HTTPException(
                status_code=422,
                detail={"code": "task_invalid", "message": f"任务 {old.task_id} 定义无效"},
            )
        source = {**old.source, "retried_from": old.run_id}
        req = TaskRunRequest(
            session_id=old.session_id,
            inputs=dict(old.inputs),
            from_step=from_step,
            source=source,
        )
        run = self._start_seeded(req, defn, old, from_step)
        if wait:
            run = self.wait_run(run.run_id, timeout=timeout)
        return run

    def _start_seeded(
        self,
        req: TaskRunRequest,
        defn: TaskDefinition,
        old: TaskRun,
        from_step: str | None,
    ) -> TaskRun:
        # 复用 start() 的校验/建 run 流程，但注入旧运行结果作为步骤结果种子。
        evaluation = self._loader.evaluate(
            defn, inputs=req.inputs, session_id=old.session_id
        )
        if not evaluation["valid"]:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "task_invalid",
                    "message": f"任务 {defn.id} 校验失败",
                    "errors": evaluation["errors"],
                    "warnings": evaluation["warnings"],
                },
            )
        if from_step:
            self._validate_from_step(defn, from_step)
        now = time.time()
        run_id = f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        run = TaskRun(
            run_id=run_id,
            task_id=defn.id,
            task_name=defn.name or defn.id,
            session_id=old.session_id,
            inputs=evaluation["inputs"],
            status="queued",
            created_at=now,
            plan=evaluation["plan"],
            source=dict(req.source or {}),
        )
        with self._lock:
            self._ensure_history_locked()
            active_id = self._active.get(run.session_id)
            active_run = self._runs.get(active_id) if active_id else None
            if active_run is not None and active_run.status in _ACTIVE_RUN_STATUSES:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "TASK_ALREADY_RUNNING",
                        "message": f"会话 {run.session_id} 已有运行中的任务: {active_id}",
                        "run_id": active_id,
                    },
                )
            self._runs[run_id] = run
            self._order.append(run_id)
            self._state_locks[run_id] = threading.RLock()
            self._active[run.session_id] = run_id
            self._cancel_events[run_id] = threading.Event()
        self._emit(run, "task.queued", f"任务重跑入队：{run.task_name}", level="info")
        self._persist(run)
        seed: dict[str, dict[str, Any]] = {}
        for step in old.steps:
            if step.status in {"succeeded", "skipped", "failed"}:
                seed[step.id] = {
                    "status": step.status,
                    "result": step.result,
                    "command_job_id": step.command_job_id,
                    "error": step.error,
                }
        thread = threading.Thread(
            target=self._run_thread,
            args=(run_id, defn, evaluation["inputs"], from_step, seed),
            name=f"task-run-{run_id}",
            daemon=True,
        )
        with self._lock:
            self._threads[run_id] = thread
        thread.start()
        return self.get_run(run_id)

    def _validate_from_step(self, defn: TaskDefinition, from_step: str) -> None:
        ids = set(collect_step_ids(defn.steps))
        matched = from_step in ids or any(sid.startswith(from_step + ".") for sid in ids)
        if not matched:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "unknown_step",
                    "message": f"from_step 不存在: {from_step}",
                },
            )

    def cancel(self, run_id: str) -> TaskRun:
        run = self.get_run(run_id)
        if run.status in _TERMINAL_RUN_STATUSES:
            return run
        with self._lock:
            event = self._cancel_events.get(run_id)
            in_memory = self._runs.get(run_id)
        if event is not None:
            event.set()
        try:
            jobs = command_service.list_jobs(run.session_id, limit=100)
        except HTTPException:
            jobs = []
        for job in jobs:
            if job.status in TERMINAL_JOB_STATUSES:
                continue
            if str((job.source or {}).get("task_run_id") or "") == run_id:
                try:
                    command_service.cancel(job.job_id, "task_canceled")
                except HTTPException:
                    pass
        if in_memory is not None and event is None and in_memory.status in _ACTIVE_RUN_STATUSES:
            # 历史记录中残留的活动状态（服务重启等）：直接标记取消。
            with self._state_lock(run_id):
                in_memory.status = "canceled"
                in_memory.finished_at = time.time()
                in_memory.error = {"code": "canceled", "message": "任务已取消"}
                self._persist(in_memory)
        return self.get_run(run_id)

    def get_run(self, run_id: str) -> TaskRun:
        if not _RUN_ID_RE.match(run_id or ""):
            raise HTTPException(status_code=400, detail=f"非法运行 ID: {run_id}")
        with self._lock:
            self._ensure_history_locked()
            run = self._runs.get(run_id)
            if run is not None:
                return run.model_copy(deep=True)
        path = task_runs_dir() / f"{run_id}.json"
        if path.is_file():
            try:
                run = TaskRun.model_validate_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=f"运行记录无效: {run_id}") from exc
            with self._lock:
                self._runs.setdefault(run.run_id, run)
                self._order.append(run.run_id)
            return run.model_copy(deep=True)
        raise HTTPException(status_code=404, detail=f"未知任务运行: {run_id}")

    def list_runs(self, task_id: str | None = None, *, limit: int = 50) -> list[TaskRun]:
        capped = max(1, min(int(limit), 500))
        with self._lock:
            self._ensure_history_locked()
            ids = list(reversed(self._order))
            runs = [self._runs[rid] for rid in ids if rid in self._runs]
        if task_id:
            runs = [run for run in runs if run.task_id == task_id]
        return [run.model_copy(deep=True) for run in runs[:capped]]

    def wait_run(self, run_id: str, timeout: float | None = None) -> TaskRun:
        deadline = None if timeout is None else time.time() + max(0.0, timeout)
        while True:
            run = self.get_run(run_id)
            if run.status in _TERMINAL_RUN_STATUSES:
                return run
            if deadline is not None and time.time() >= deadline:
                return run
            time.sleep(0.05)

    def clear(self) -> None:
        with self._lock:
            self._runs.clear()
            self._order.clear()
            self._active.clear()
            self._threads.clear()
            self._cancel_events.clear()
            self._state_locks.clear()
            self._history_loaded = False

    def active_run_for_session(self, session_id: str) -> TaskRun | None:
        with self._lock:
            active_id = self._active.get(session_id)
            if not active_id:
                return None
            run = self._runs.get(active_id)
            if run is None or run.status not in _ACTIVE_RUN_STATUSES:
                return None
            return run.model_copy(deep=True)

    # ------------------------------------------------------------------
    # 运行线程
    # ------------------------------------------------------------------
    def _run_thread(
        self,
        run_id: str,
        defn: TaskDefinition,
        inputs: dict[str, Any],
        from_step: str | None,
        seed: dict[str, dict[str, Any]],
    ) -> None:
        run = self._runs[run_id]
        cancel_event = self._cancel_events[run_id]
        lock = self._state_lock(run_id)
        now = time.time()
        deadline = now + defn.timeout_s
        ctx = _Ctx(inputs=inputs)
        ctx.steps.update(seed)
        ex = _Execution(self, run, defn, ctx, cancel_event, deadline)
        try:
            ex.shared_macros, _macro_errors = self._loader.shared_macros()
        except Exception:  # noqa: BLE001
            ex.shared_macros = {}
        final_status = "failed"
        final_error: dict[str, Any] | None = None
        step_error: StepFailure | None = None
        try:
            # 解析任务级变量（可引用 inputs 与先前变量）
            for name, value in defn.vars.items():
                ctx.vars[name] = substitute(value, ctx)
            with lock:
                run.status = "running"
                run.started_at = now
                self._persist(run)
            self._publish(run, "task.started")
            self._log(run, "task.started", f"任务开始：{run.task_name}", data={"inputs": inputs})
            self._prepare_session(ex)
            try:
                if from_step:
                    skipped = self._skip_before(defn, from_step, ex)
                    steps_to_run = self._steps_from(defn, from_step)
                    if skipped:
                        self._log(
                            run,
                            "task.steps_skipped",
                            f"从步骤 {from_step} 重跑，跳过 {skipped} 个前序步骤",
                        )
                    self._exec_sequence(steps_to_run, "", ex, top_total=len(defn.steps))
                else:
                    self._exec_sequence(defn.steps, "", ex, top_total=len(defn.steps))
            except StepCanceled:
                raise
            except StepFailure as exc:
                step_error = exc
                if defn.on_failure != "continue_verify":
                    if exc.status == "timed_out":
                        final_status = "timed_out"
                        final_error = {
                            "code": exc.code,
                            "message": exc.message,
                            **({"step_id": exc.step_id} if exc.step_id else {}),
                        }
                    else:
                        final_status = "failed"
                        final_error = exc.error()
                else:
                    self._log(
                        run,
                        "task.step_error_continued",
                        f"步骤失败但继续执行 verify：{exc.message}",
                        level="warning",
                        step_id=exc.step_id or "",
                        data=exc.error(),
                    )
            if step_error is None or defn.on_failure == "continue_verify":
                verify_failed = self._run_verify(ex)
                with lock:
                    run.artifacts = self._collect_artifacts(defn, run, ctx)
                    run.outputs = self._build_outputs(run, ctx)
                if verify_failed and defn.fail_on_verify:
                    if final_status != "failed" or final_error is None:
                        final_status = "failed"
                        failed_ids = [
                            str(item.get("id"))
                            for item in run.verify_results
                            if not item.get("passed")
                        ]
                        final_error = {
                            "code": "verification_failed",
                            "message": f"{len(failed_ids)} 项校验未通过: {', '.join(failed_ids)}",
                            "verify": failed_ids,
                        }
                elif step_error is not None:
                    final_status = "failed"
                    final_error = step_error.error()
                else:
                    final_status = "succeeded"
                    final_error = None
            else:
                with lock:
                    run.artifacts = self._collect_artifacts(defn, run, ctx)
                    run.outputs = self._build_outputs(run, ctx)
        except StepCanceled:
            final_status = "canceled"
            final_error = {"code": "canceled", "message": "任务已取消"}
        except _RunAbort as exc:
            final_status = exc.status
            final_error = {"code": exc.code, "message": exc.message}
        except StepFailure as exc:
            final_status = "timed_out" if exc.status == "timed_out" else "failed"
            final_error = exc.error()
        except Exception as exc:  # noqa: BLE001 - 兜底，避免线程静默死亡
            final_status = "failed"
            final_error = {
                "code": "internal_error",
                "message": f"{type(exc).__name__}: {exc}",
            }
        finally:
            finished_at = time.time()
            with lock:
                run.status = final_status  # type: ignore[assignment]
                run.finished_at = finished_at
                run.error = final_error
                run.current_step_id = None
                if final_status == "succeeded":
                    run.progress = 1.0
                self._persist(run)
                snapshot = run.model_copy(deep=True)
            with self._lock:
                if self._active.get(run.session_id) == run_id:
                    self._active.pop(run.session_id, None)
                self._threads.pop(run_id, None)
                self._cancel_events.pop(run_id, None)
            level = (
                "info"
                if final_status == "succeeded"
                else "warning"
                if final_status == "canceled"
                else "error"
            )
            message = (
                f"任务完成：{snapshot.task_name}"
                if final_status == "succeeded"
                else f"任务结束（{final_status}）：{snapshot.task_name}"
            )
            self._publish(
                snapshot,
                "task.finished",
                error=final_error,
                duration_s=round((finished_at - created(snapshot)), 3),
            )
            self._log(
                snapshot,
                "task.finished",
                message,
                level=level,
                data={"status": final_status, "error": final_error},
            )
            with self._lock:
                self._state_locks.pop(run_id, None)

    # ------------------------------------------------------------------
    # 会话准备
    # ------------------------------------------------------------------
    def _prepare_session(self, ex: _Execution) -> None:
        defn = ex.defn
        session_id = ex.session_id
        if defn.session.ensure_running:
            running = state.runtime_view(session_id)[0]
            if not running:
                cfg = state.get(session_id)
                try:
                    _launch_runtime(cfg, session_id, "")
                except HTTPException as exc:
                    raise _RunAbort(
                        "failed", "session_start_failed", f"启动会话失败: {exc.detail}"
                    ) from exc
                wait_until = time.time() + defn.session.startup_timeout_s
                while time.time() < wait_until:
                    if ex.cancel_event.is_set():
                        raise StepCanceled()
                    if state.runtime_view(session_id)[0]:
                        running = True
                        break
                    ex.cancel_event.wait(0.2)
                if not running:
                    raise _RunAbort(
                        "failed",
                        "session_start_timeout",
                        f"等待会话 {session_id} 上线超时"
                        f"（{defn.session.startup_timeout_s:g}s）",
                    )
        if defn.session.reset_before:
            if ex.cancel_event.is_set():
                raise StepCanceled()
            try:
                job = command_service.submit(
                    session_id,
                    command={"kind": "world.reset"},
                    source={
                        "task_run_id": ex.run.run_id,
                        "task_id": ex.run.task_id,
                        "step_id": "session.reset",
                        "client": "task_runner",
                    },
                )
            except HTTPException as exc:
                raise _RunAbort(
                    "failed", "reset_failed", f"reset_before 提交失败: {exc.detail}"
                ) from exc
            terminal = self._wait_job_terminal(
                job.job_id, cancel_event=ex.cancel_event, deadline=ex.deadline
            )
            if terminal.status != "succeeded":
                raise _RunAbort(
                    "failed",
                    "reset_failed",
                    f"reset_before 执行失败: {terminal.message or terminal.status}",
                )

    # ------------------------------------------------------------------
    # 序列与步骤执行
    # ------------------------------------------------------------------
    def _mark_skipped(self, step: StepSpec, prefix: str, ex: _Execution) -> None:
        full_id = f"{prefix}{step.id}"
        state_obj = TaskStepState(id=full_id, name=step.name, type="skipped")
        with ex.lock:
            state_obj.status = "skipped"
            state_obj.started_at = time.time()
            state_obj.finished_at = state_obj.started_at
            ex.run.steps.append(state_obj)
            ex.ctx.steps.setdefault(full_id, {"status": "skipped"})
            self._persist(ex.run)
        self._publish_step(ex.run, "task.step.skipped", state_obj)
        self._log(
            ex.run,
            "task.step.skipped",
            f"跳过步骤：{step.name or full_id}",
            step_id=full_id,
            data={"reason": "goto"},
        )

    def _exec_sequence(
        self,
        steps: list[StepSpec],
        prefix: str,
        ex: _Execution,
        *,
        top_total: int | None = None,
    ) -> None:
        index = 0
        total = top_total or len(steps)
        while index < len(steps):
            if ex.cancel_event.is_set():
                raise StepCanceled()
            if time.time() > ex.deadline:
                raise StepFailure(
                    "task_timeout",
                    f"任务运行超过 timeout_s={ex.defn.timeout_s:g}",
                    status="timed_out",
                    retryable=False,
                )
            step = steps[index]
            full_id = f"{prefix}{step.id}"
            try:
                self._execute_step(step, prefix, ex)
                index += 1
            except StepGoto as goto:
                target = goto.target
                found = None
                for j in range(index + 1, len(steps)):
                    candidate = f"{prefix}{steps[j].id}"
                    if (
                        candidate == target
                        or steps[j].id == target
                        or target.startswith(candidate + ".")
                    ):
                        found = j
                        break
                if found is None:
                    if not prefix:
                        raise StepFailure(
                            "unknown_goto",
                            f"on_failure.goto 目标不存在: {target}",
                            retryable=False,
                        ) from None
                    raise
                for j in range(index + 1, found):
                    self._mark_skipped(steps[j], prefix, ex)
                index = found
            except StepFailure as exc:
                if exc.step_id is None:
                    exc.step_id = full_id
                raise
            if not prefix and total > 0:
                with ex.lock:
                    ex.run.progress = min(0.99, (index) / total)

    def _steps_from(self, defn: TaskDefinition, from_step: str) -> list[StepSpec]:
        for step in defn.steps:
            if (
                step.id == from_step
                or from_step.startswith(step.id + ".")
                or step.id.startswith(from_step + ".")
            ):
                start_index = defn.steps.index(step)
                return defn.steps[start_index:]
        return defn.steps

    def _skip_before(self, defn: TaskDefinition, from_step: str, ex: _Execution) -> int:
        skipped = 0
        stop_index = None
        for idx, step in enumerate(defn.steps):
            if (
                step.id == from_step
                or from_step.startswith(step.id + ".")
                or step.id.startswith(from_step + ".")
            ):
                stop_index = idx
                break
        if stop_index is None:
            return 0
        for step in defn.steps[:stop_index]:
            state_obj = TaskStepState(
                id=step.id,
                name=step.name,
                type="skipped",
                status="skipped",
                started_at=time.time(),
                finished_at=time.time(),
            )
            with ex.lock:
                ex.run.steps.append(state_obj)
            skipped += 1
        # 保留旧运行中这些步骤的已有状态：用旧步骤名与结果（如已存在）覆盖 skipped 语义。
        with ex.lock:
            ex.run.progress = min(0.99, skipped / max(1, len(defn.steps)))
        return skipped

    def _execute_step(self, step: StepSpec, prefix: str, ex: _Execution) -> str:
        run = ex.run
        ctx = ex.ctx
        full_id = f"{prefix}{step.id}"
        step_type, kind, ref = self._describe_step(step)
        state_obj = TaskStepState(
            id=full_id,
            name=step.name,
            type=step_type,
            kind=kind,
            ref=ref,
            status="pending",
        )
        if step_type == "macro":
            state_obj.children = []
        if step.steps is not None and step_type == "group":
            state_obj.children = collect_step_ids(step.steps, f"{full_id}.")
        elif step.parallel is not None:
            state_obj.children = collect_step_ids(step.parallel, f"{full_id}.")
        elif step.for_each is not None:
            state_obj.children = collect_step_ids(step.for_each.steps, f"{full_id}.")
        with ex.lock:
            run.steps.append(state_obj)
            if not prefix:
                run.current_step_id = full_id
            self._persist(run)

        # 1) when 条件
        try:
            cond = evaluate_condition(step.when, ctx)
        except TemplateError as exc:
            return self._fail_step(
                step, state_obj, ex, StepFailure(exc.code, exc.message, retryable=False)
            )
        except Exception as exc:  # noqa: BLE001
            return self._fail_step(
                step,
                state_obj,
                ex,
                StepFailure("invalid_condition", f"when 求值失败: {exc}", retryable=False),
            )
        if not cond:
            with ex.lock:
                state_obj.status = "skipped"
                state_obj.started_at = time.time()
                state_obj.finished_at = state_obj.started_at
                ctx.steps.setdefault(full_id, {"status": "skipped"})
                self._persist(run)
            self._publish_step(run, "task.step.skipped", state_obj)
            self._log(
                run,
                "task.step.skipped",
                f"条件不满足，跳过步骤：{step.name or full_id}",
                step_id=full_id,
                data={"when": step.when},
            )
            return "skipped"

        with ex.lock:
            state_obj.status = "running"
            state_obj.started_at = time.time()
            self._persist(run)
        self._publish_step(run, "task.step.started", state_obj)
        self._log(
            run,
            "task.step.started",
            f"步骤开始：{step.name or full_id}",
            step_id=full_id,
            data={"type": step_type, "kind": kind, "ref": ref},
        )

        retry = step.retry
        max_attempts = retry.max_attempts if retry is not None else 1
        retry_on = set(retry.on) if retry is not None else {"failed", "timed_out"}
        backoff = retry.backoff_s if retry is not None else 0.0
        read_only = False
        failure: StepFailure | None = None
        for attempt in range(1, max_attempts + 1):
            state_obj.attempts = attempt
            try:
                if step.delay_s is not None:
                    result = self._action_delay(step, ex)
                elif step.wait_for is not None:
                    result, read_only = self._action_wait_for(step, state_obj, full_id, ex)
                elif step.assert_spec is not None:
                    result = self._action_assert(step, state_obj, full_id, ex)
                elif step.steps is not None:
                    result = self._action_group(step, state_obj, full_id, ex)
                elif step.parallel is not None:
                    result = self._action_parallel(step, state_obj, full_id, ex)
                elif step.for_each is not None:
                    result = self._action_for_each(step, state_obj, full_id, ex)
                elif step.use is not None:
                    resolved = self._resolve_use(step, ex)
                    if resolved[0] == "macro":
                        _, macro_name, macro_with = resolved
                        result = self._action_macro(
                            macro_name, macro_with, state_obj, full_id, ex
                        )
                    else:
                        _, command, command_ref = resolved
                        read_only = command["kind"] in get_catalog().read_only_kinds
                        state_obj.kind = command["kind"]
                        state_obj.ref = command_ref
                        result = self._action_command(
                            step, command, state_obj, full_id, ex, attempt
                        )
                else:
                    raise StepFailure("invalid_step", "步骤没有可执行动作", retryable=False)
            except StepGoto:
                with ex.lock:
                    state_obj.status = "failed"
                    state_obj.finished_at = time.time()
                    self._persist(run)
                raise
            except StepCanceled:
                with ex.lock:
                    state_obj.status = "canceled"
                    state_obj.error = {"code": "canceled", "message": "任务已取消"}
                    state_obj.finished_at = time.time()
                    self._persist(run)
                self._publish_step(run, "task.step.failed", state_obj)
                self._log(
                    run,
                    "task.step.failed",
                    f"步骤取消：{step.name or full_id}",
                    level="warning",
                    step_id=full_id,
                    data=state_obj.error,
                )
                raise
            except StepFailure as exc:
                failure = exc
                should_retry = (
                    retry is not None
                    and attempt < max_attempts
                    and exc.retryable
                    and exc.status in retry_on
                    and not read_only
                )
                if should_retry:
                    with ex.lock:
                        state_obj.error = exc.error()
                        self._persist(run)
                    self._log(
                        run,
                        "task.step.retry",
                        f"步骤失败，准备第 {attempt + 1}/{max_attempts} 次重试："
                        f"{step.name or full_id}（{exc.message}）",
                        level="warning",
                        step_id=full_id,
                        data={"attempt": attempt, **exc.error()},
                    )
                    sleep_until = time.time() + backoff
                    while time.time() < sleep_until:
                        if ex.cancel_event.is_set():
                            raise StepCanceled() from None
                        ex.cancel_event.wait(0.05)
                    continue
                break
            else:
                with ex.lock:
                    state_obj.status = "succeeded"
                    state_obj.error = None
                    state_obj.finished_at = time.time()
                    if step.record and isinstance(result, dict):
                        state_obj.result = result
                        ctx.steps[full_id] = {
                            "status": "succeeded",
                            "result": result,
                            "command_job_id": state_obj.command_job_id,
                        }
                        alias = _LOOP_INDEX_RE.sub(".", full_id)
                        if alias != full_id:
                            ctx.steps[alias] = ctx.steps[full_id]
                    else:
                        ctx.steps[full_id] = {
                            "status": "succeeded",
                            "result": None,
                            "command_job_id": state_obj.command_job_id,
                        }
                    self._persist(run)
                self._publish_step(run, "task.step.succeeded", state_obj)
                self._log(
                    run,
                    "task.step.succeeded",
                    f"步骤完成：{step.name or full_id}",
                    step_id=full_id,
                    data={"type": step_type, "result": state_obj.result},
                )
                return "succeeded"

        assert failure is not None
        if failure.code == "task_timeout" and failure.status == "timed_out":
            with ex.lock:
                state_obj.status = "timed_out"
                state_obj.error = failure.error()
                state_obj.finished_at = time.time()
                ctx.steps[full_id] = {"status": "timed_out", "result": None}
                self._persist(run)
            self._publish_step(run, "task.step.failed", state_obj)
            self._log(
                run,
                "task.step.failed",
                f"步骤超时：{step.name or full_id}",
                level="error",
                step_id=full_id,
                data=state_obj.error,
            )
            failure.step_id = failure.step_id or full_id
            raise failure
        return self._fail_step(step, state_obj, ex, failure)

    def _fail_step(
        self, step: StepSpec, state_obj: TaskStepState, ex: _Execution, failure: StepFailure
    ) -> str:
        run = ex.run
        full_id = state_obj.id
        status = failure.status
        with ex.lock:
            state_obj.status = status  # type: ignore[assignment]
            state_obj.error = failure.error()
            state_obj.finished_at = time.time()
            ex.ctx.steps[full_id] = {"status": status, "result": None}
            self._persist(run)
        self._publish_step(run, "task.step.failed", state_obj)
        self._log(
            run,
            "task.step.failed",
            f"步骤失败：{step.name or full_id}（{failure.message}）",
            level="error" if status == "failed" else "warning",
            step_id=full_id,
            data=state_obj.error,
        )
        if failure.step_id is None:
            failure.step_id = full_id
        policy = step.on_failure
        if policy == "continue":
            self._log(
                run,
                "task.step.continued",
                f"步骤失败但忽略（on_failure=continue）：{step.name or full_id}",
                level="warning",
                step_id=full_id,
            )
            return "failed"
        if isinstance(policy, dict) and policy.get("goto"):
            raise StepGoto(str(policy["goto"]))
        raise failure

    def _describe_step(self, step: StepSpec) -> tuple[str, str, str]:
        if step.delay_s is not None:
            return "delay", "delay", ""
        if step.wait_for is not None:
            command = step.wait_for.command or {}
            return "wait_for", str(command.get("kind") or ""), "wait"
        if step.assert_spec is not None:
            return "assert", step.assert_spec.kind, ""
        if step.steps is not None:
            return "group", "", ""
        if step.parallel is not None:
            return "parallel", "", ""
        if step.for_each is not None:
            return "for_each", "", ""
        use = step.use
        if isinstance(use, str):
            if use.startswith("macro:"):
                return "macro", "", use.split(":", 1)[1].strip()
            return "command", "", use
        if isinstance(use, dict):
            if use.get("macro"):
                return "macro", "", str(use["macro"]).strip()
            return "command", str(use.get("kind") or ""), str(use.get("kind") or "")
        return "command", "", ""

    # ------------------------------------------------------------------
    # 动作：延时 / 命令 / 等待 / 断言 / 控制流 / 宏
    # ------------------------------------------------------------------
    def _action_delay(self, step: StepSpec, ex: _Execution) -> dict[str, Any]:
        seconds = max(0.0, float(step.delay_s or 0.0))
        end = time.time() + seconds
        while True:
            if ex.cancel_event.is_set():
                raise StepCanceled()
            remaining = end - time.time()
            if remaining <= 0:
                break
            if time.time() > ex.deadline:
                raise StepFailure(
                    "task_timeout",
                    f"任务运行超过 timeout_s={ex.defn.timeout_s:g}",
                    status="timed_out",
                    retryable=False,
                )
            ex.cancel_event.wait(min(remaining, 0.05))
        return {"slept_s": seconds}

    def _session_commands(self, session_id: str) -> dict[str, dict[str, Any]]:
        try:
            cfg = state.get(session_id)
        except HTTPException:
            return {}
        return {item.id: item.model_dump() for item in cfg.commands}

    def _resolve_use(
        self, step: StepSpec, ex: _Execution
    ) -> tuple[str, str, dict[str, Any]] | tuple[str, dict[str, Any], str]:
        """解析 step.use：返回 (\"macro\", name, with_args) 或 (\"command\", normalized, ref)。"""
        ctx = ex.ctx
        use = step.use
        overrides = {**step.inputs, **step.with_args}
        if isinstance(use, str):
            ref = use.strip()
            if ref.startswith("macro:"):
                name = ref.split(":", 1)[1].strip()
                return "macro", name, substitute(overrides, ctx)
            template = ex.defn.commands.get(ref)
            if template is None:
                template = self._session_commands(ex.session_id).get(ref)
            if template is None:
                raise StepFailure("unknown_command", f"命令引用不存在: {ref}", retryable=False)
            try:
                raw = substitute(template, ctx)
                merged = _merge_overrides(raw, substitute(overrides, ctx))
                merged["id"] = ref
                normalized = normalize_command(merged)
            except TemplateError as exc:
                raise StepFailure(exc.code, exc.message, retryable=False) from exc
            except CommandValidationError as exc:
                raise StepFailure(
                    "invalid_command",
                    f"命令 {ref} 参数无效: {exc.message}",
                    detail={"code": exc.code, "detail": exc.detail},
                    retryable=False,
                ) from exc
            return "command", normalized, ref
        if isinstance(use, dict):
            if use.get("macro"):
                name = str(use["macro"]).strip()
                with_args = {**(use.get("with") or {}), **step.with_args}
                try:
                    return "macro", name, substitute(with_args, ctx)
                except TemplateError as exc:
                    raise StepFailure(exc.code, exc.message, retryable=False) from exc
            try:
                raw = substitute(use, ctx)
                merged = _merge_overrides(raw, substitute(overrides, ctx))
                normalized = normalize_command(merged)
            except TemplateError as exc:
                raise StepFailure(exc.code, exc.message, retryable=False) from exc
            except CommandValidationError as exc:
                raise StepFailure(
                    "invalid_command",
                    f"内联命令参数无效: {exc.message}",
                    detail={"code": exc.code, "detail": exc.detail},
                    retryable=False,
                ) from exc
            ref = str(normalized.get("id") or raw.get("id") or normalized["kind"])
            return "command", normalized, ref
        raise StepFailure("invalid_step", "步骤缺少 use", retryable=False)

    def _action_command(
        self,
        step: StepSpec,
        command: dict[str, Any],
        state_obj: TaskStepState,
        full_id: str,
        ex: _Execution,
        attempt: int,
    ) -> dict[str, Any]:
        run = ex.run
        try:
            job = command_service.submit(
                ex.session_id,
                command=command,
                timeout_s=step.timeout_s,
                idempotency_key=f"{run.run_id}:{full_id}:{attempt}",
                source={
                    "task_run_id": run.run_id,
                    "task_id": run.task_id,
                    "step_id": full_id,
                    "client": "task_runner",
                },
            )
        except HTTPException as exc:
            raise self._http_to_failure(exc, job_id=None) from exc
        with ex.lock:
            state_obj.command_job_id = job.job_id
            self._persist(run)
        self._publish_step_alias(
            run,
            "task.step.progress",
            state_obj,
            job_id=job.job_id,
            progress=0.0,
            message=f"已提交命令 {command['kind']}（{job.job_id}）",
        )
        terminal = self._wait_job_terminal(
            job.job_id,
            cancel_event=ex.cancel_event,
            deadline=ex.deadline,
            state_obj=state_obj,
            run=run,
        )
        if terminal.status == "succeeded":
            return dict(terminal.result or {})
        if terminal.status == "canceled" and ex.cancel_event.is_set():
            raise StepCanceled()
        raise self._job_failure(terminal)

    def _http_to_failure(self, exc: HTTPException, *, job_id: str | None) -> StepFailure:
        detail = exc.detail
        if exc.status_code == 409:
            return StepFailure(
                "simulator_not_running",
                str(detail),
                job_id=job_id,
                retryable=False,
            )
        if isinstance(detail, dict):
            return StepFailure(
                str(detail.get("code") or "command_rejected"),
                str(detail.get("message") or detail),
                job_id=job_id,
                detail=detail,
                retryable=False,
            )
        if exc.status_code == 404:
            return StepFailure("not_found", str(detail), job_id=job_id, retryable=False)
        return StepFailure(
            "command_rejected",
            str(detail),
            job_id=job_id,
            detail={"status_code": exc.status_code, "detail": detail},
            retryable=False,
        )

    def _job_failure(self, job: CommandJob) -> StepFailure:
        error = job.error or {}
        if job.status == "canceled":
            return StepFailure(
                str(error.get("code") or "canceled"),
                str(error.get("message") or job.message or "命令已取消"),
                status="canceled",
                job_id=job.job_id,
                detail=error or None,
            )
        if job.status == "timed_out":
            return StepFailure(
                "timeout",
                str(error.get("message") or job.message or "命令执行超时"),
                status="timed_out",
                job_id=job.job_id,
                detail=error or None,
            )
        return StepFailure(
            str(error.get("code") or "command_failed"),
            str(error.get("message") or job.message or "命令执行失败"),
            status="failed",
            job_id=job.job_id,
            detail=error or None,
        )

    def _cancel_job(self, job_id: str, reason: str) -> None:
        try:
            command_service.cancel(job_id, reason)
            command_service.wait_job(job_id, timeout=1.0)
        except HTTPException:
            pass

    def _wait_job_terminal(
        self,
        job_id: str,
        *,
        cancel_event: threading.Event,
        deadline: float,
        state_obj: TaskStepState | None = None,
        run: TaskRun | None = None,
    ) -> CommandJob:
        while True:
            if cancel_event.is_set():
                self._cancel_job(job_id, "task_canceled")
                raise StepCanceled()
            try:
                job = command_service.wait_job(job_id, timeout=0.1)
            except HTTPException as exc:
                raise self._http_to_failure(exc, job_id=job_id) from exc
            if job.status in TERMINAL_JOB_STATUSES:
                return job
            if time.time() > deadline:
                self._cancel_job(job_id, "task_timeout")
                raise StepFailure(
                    "task_timeout",
                    "任务运行超时",
                    status="timed_out",
                    retryable=False,
                    job_id=job_id,
                )
            if run is not None and state_obj is not None and job.progress > 0:
                self._publish_step_alias(
                    run,
                    "task.step.progress",
                    state_obj,
                    job_id=job_id,
                    progress=job.progress,
                    message=job.message,
                )

    def _run_read_job(
        self,
        command_payload: dict[str, Any],
        *,
        full_id: str,
        ex: _Execution,
        state_obj: TaskStepState | None,
        idempotency_suffix: str,
        timeout_s: float | None = None,
    ) -> CommandJob:
        try:
            normalized = normalize_command(command_payload)
        except CommandValidationError as exc:
            raise StepFailure(
                "invalid_command",
                exc.message,
                detail={"code": exc.code, "detail": exc.detail},
                retryable=False,
            ) from exc
        try:
            job = command_service.submit(
                ex.session_id,
                command=normalized,
                timeout_s=timeout_s,
                idempotency_key=f"{ex.run.run_id}:{full_id}:{idempotency_suffix}",
                source={
                    "task_run_id": ex.run.run_id,
                    "task_id": ex.run.task_id,
                    "step_id": full_id,
                    "client": "task_runner",
                },
            )
        except HTTPException as exc:
            raise self._http_to_failure(exc, job_id=None) from exc
        if state_obj is not None:
            with ex.lock:
                state_obj.command_job_id = job.job_id
                self._persist(ex.run)
        return self._wait_job_terminal(
            job.job_id,
            cancel_event=ex.cancel_event,
            deadline=ex.deadline,
            state_obj=state_obj,
            run=ex.run,
        )

    def _action_wait_for(
        self,
        step: StepSpec,
        state_obj: TaskStepState,
        full_id: str,
        ex: _Execution,
    ) -> tuple[dict[str, Any], bool]:
        spec = step.wait_for
        assert spec is not None
        ctx = ex.ctx
        total_timeout = spec.timeout_s if step.timeout_s is None else min(spec.timeout_s, step.timeout_s)
        try:
            command_payload = substitute(spec.command, ctx)
        except TemplateError as exc:
            raise StepFailure(exc.code, exc.message, retryable=False) from exc
        if not isinstance(command_payload, dict):
            raise StepFailure("invalid_command", "wait_for.command 必须是对象", retryable=False)
        started = time.time()
        last_result: dict[str, Any] | None = None
        attempt_no = 0
        while True:
            if ex.cancel_event.is_set():
                raise StepCanceled()
            if time.time() > ex.deadline:
                raise StepFailure(
                    "task_timeout",
                    f"任务运行超过 timeout_s={ex.defn.timeout_s:g}",
                    status="timed_out",
                    retryable=False,
                )
            if time.time() - started > total_timeout:
                raise StepFailure(
                    "wait_timeout",
                    f"wait_for 超过 {total_timeout:g}s（字段 {spec.until.field} 未满足条件）",
                    status="timed_out",
                    detail={"field": spec.until.field, "op": spec.until.op},
                )
            attempt_no += 1
            try:
                job = self._run_read_job(
                    command_payload,
                    full_id=full_id,
                    ex=ex,
                    state_obj=state_obj,
                    idempotency_suffix=f"wait:{attempt_no}",
                    timeout_s=max(1.0, min(5.0, total_timeout + 1.0)),
                )
            except StepFailure as exc:
                if exc.code == "task_timeout" or exc.status == "timed_out":
                    raise
                raise
            if job.status == "succeeded":
                result = dict(job.result or {})
                last_result = result
                try:
                    expected = substitute(spec.until.value, ctx)
                except TemplateError as exc:
                    raise StepFailure(exc.code, exc.message, retryable=False) from exc
                actual = _get_field(result, spec.until.field)
                if compare_values(spec.until.op, actual, expected, spec.until.tolerance):
                    return result, True
            elif job.status == "canceled" and ex.cancel_event.is_set():
                raise StepCanceled()
            elif job.status in {"failed", "timed_out", "canceled"}:
                raise self._job_failure(job)
            wait_until = time.time() + spec.interval_s
            while time.time() < wait_until:
                if ex.cancel_event.is_set():
                    raise StepCanceled()
                if time.time() > ex.deadline:
                    raise StepFailure(
                        "task_timeout",
                        f"任务运行超过 timeout_s={ex.defn.timeout_s:g}",
                        status="timed_out",
                        retryable=False,
                    )
                ex.cancel_event.wait(min(0.05, max(0.0, wait_until - time.time())))
        # 不会到达：循环以 return/raise 结束。
        return dict(last_result or {}), True

    def _action_assert(
        self,
        step: StepSpec,
        state_obj: TaskStepState,
        full_id: str,
        ex: _Execution,
    ) -> dict[str, Any]:
        spec = step.assert_spec
        assert spec is not None
        ctx = ex.ctx
        try:
            if spec.kind == "pose_near":
                target = substitute(spec.target, ctx)
                position = substitute(spec.position, ctx)
                if not isinstance(position, (list, tuple)) or len(position) != 3:
                    raise StepFailure(
                        "missing_parameter",
                        "pose_near 需要 3 元 position",
                        retryable=False,
                    )
                job = self._run_read_job(
                    {"kind": "object.get_pose", "target": target},
                    full_id=full_id,
                    ex=ex,
                    state_obj=state_obj,
                    idempotency_suffix="assert",
                )
                if job.status != "succeeded":
                    raise self._job_failure(job)
                result = dict(job.result or {})
                actual = result.get("position", _MISSING)
                if not compare_values("near", actual, position, spec.tolerance):
                    raise StepFailure(
                        "assertion_failed",
                        spec.message
                        or f"pose_near 断言失败：{target} 位置 {actual if actual is not _MISSING else '缺失'} "
                        f"距目标 {position} 超过 tolerance={spec.tolerance:g}",
                        detail={
                            "kind": "pose_near",
                            "target": target,
                            "actual": None if actual is _MISSING else actual,
                            "expected": position,
                            "tolerance": spec.tolerance,
                        },
                        retryable=False,
                    )
                return {
                    "passed": True,
                    "kind": "pose_near",
                    "target": target,
                    "actual": actual,
                    "expected": position,
                    "tolerance": spec.tolerance,
                }
            command_payload = substitute(spec.command, ctx)
            if not isinstance(command_payload, dict):
                raise StepFailure("invalid_command", "assert.command 必须是对象", retryable=False)
            job = self._run_read_job(
                command_payload,
                full_id=full_id,
                ex=ex,
                state_obj=state_obj,
                idempotency_suffix="assert",
            )
            if job.status != "succeeded":
                raise self._job_failure(job)
            result = dict(job.result or {})
            actual = _get_field(result, spec.field)
            expected = substitute(spec.value, ctx)
            if not compare_values(spec.op, actual, expected, spec.tolerance):
                raise StepFailure(
                    "assertion_failed",
                    spec.message
                    or f"字段断言失败：{spec.field} {spec.op} {expected!r}，实际 "
                    f"{actual if actual is not _MISSING else '缺失'}",
                    detail={
                        "kind": "field",
                        "field": spec.field,
                        "op": spec.op,
                        "actual": None if actual is _MISSING else actual,
                        "expected": expected,
                        "tolerance": spec.tolerance,
                    },
                    retryable=False,
                )
            return {
                "passed": True,
                "kind": "field",
                "field": spec.field,
                "op": spec.op,
                "actual": actual,
                "expected": expected,
            }
        except TemplateError as exc:
            raise StepFailure(exc.code, exc.message, retryable=False) from exc

    def _action_group(
        self,
        step: StepSpec,
        state_obj: TaskStepState,
        full_id: str,
        ex: _Execution,
    ) -> dict[str, Any]:
        children = step.steps or []
        child_prefix = f"{full_id}."
        if not state_obj.children:
            state_obj.children = collect_step_ids(children, child_prefix)
        self._exec_sequence(children, child_prefix, ex)
        return {"children": len(children)}

    def _action_parallel(
        self,
        step: StepSpec,
        state_obj: TaskStepState,
        full_id: str,
        ex: _Execution,
    ) -> dict[str, Any]:
        children = step.parallel or []
        child_prefix = f"{full_id}."
        if not state_obj.children:
            state_obj.children = collect_step_ids(children, child_prefix)
        errors: list[BaseException] = []
        lock = threading.Lock()

        def run_child(child: StepSpec) -> None:
            try:
                self._exec_sequence([child], child_prefix, ex)
            except BaseException as exc:  # noqa: BLE001 - 汇总后由父步骤统一处理
                with lock:
                    errors.append(exc)

        threads = [
            threading.Thread(
                target=run_child,
                args=(child,),
                name=f"task-{ex.run.run_id}-{full_id}-{child.id}",
                daemon=True,
            )
            for child in children
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if errors:
            first = errors[0]
            if isinstance(first, (StepCanceled, StepGoto, StepFailure)):
                raise first
            raise StepFailure(
                "internal_error",
                f"{type(first).__name__}: {first}",
                retryable=False,
            )
        return {"children": len(children)}

    def _action_for_each(
        self,
        step: StepSpec,
        state_obj: TaskStepState,
        full_id: str,
        ex: _Execution,
    ) -> dict[str, Any]:
        spec = step.for_each
        assert spec is not None
        try:
            items = substitute(spec.items, ex.ctx)
        except TemplateError as exc:
            raise StepFailure(exc.code, exc.message, retryable=False) from exc
        if isinstance(items, str):
            # 允许逗号分隔字符串兜底
            items = [part.strip() for part in items.split(",") if part.strip()]
        if not isinstance(items, (list, tuple)):
            raise StepFailure(
                "invalid_items",
                f"for_each.items 需要数组，实际为 {type(items).__name__}",
                retryable=False,
            )
        child_prefix = f"{full_id}."
        if not state_obj.children:
            state_obj.children = collect_step_ids(spec.steps, child_prefix)
        for index, item in enumerate(items):
            if ex.cancel_event.is_set():
                raise StepCanceled()
            loop_prefix = f"{full_id}[{index}]."
            item_ctx = ex.ctx.child(item=item, item_index=index)
            loop_ex = _Execution(
                self, ex.run, ex.defn, item_ctx, ex.cancel_event, ex.deadline
            )
            loop_ex.shared_macros = ex.shared_macros
            self._exec_sequence(spec.steps, loop_prefix, loop_ex)
            with ex.lock:
                ex.run.progress = max(
                    ex.run.progress,
                    min(0.99, (index + 1) / max(1, len(items)) * 0.5 + 0.0),
                )
        return {"count": len(items), "as": spec.as_}

    def _action_macro(
        self,
        name: str,
        with_args: dict[str, Any],
        state_obj: TaskStepState,
        full_id: str,
        ex: _Execution,
    ) -> dict[str, Any]:
        macro = ex.defn.macros.get(name) or ex.shared_macros.get(name)
        if macro is None:
            raise StepFailure("unknown_macro", f"宏不存在: {name}", retryable=False)
        resolved_params: dict[str, Any] = {}
        for pname, pspec in macro.params.items():
            if pname in with_args:
                resolved_params[pname] = with_args[pname]
            elif pspec.default is not None:
                resolved_params[pname] = pspec.default
            elif pspec.required:
                raise StepFailure(
                    "missing_macro_param",
                    f"宏 {name} 缺少必填参数: {pname}",
                    retryable=False,
                )
            else:
                resolved_params[pname] = None
        extras = [key for key in with_args if key not in macro.params]
        if extras:
            raise StepFailure(
                "unknown_macro_param",
                f"宏 {name} 未声明参数: {', '.join(sorted(extras))}",
                retryable=False,
            )
        child_prefix = f"{full_id}."
        if not state_obj.children:
            state_obj.children = collect_step_ids(macro.steps, child_prefix)
        child_ctx = ex.ctx.child(params=resolved_params)
        child_ex = _Execution(self, ex.run, ex.defn, child_ctx, ex.cancel_event, ex.deadline)
        child_ex.shared_macros = ex.shared_macros
        self._exec_sequence(macro.steps, child_prefix, child_ex)
        return {"macro": name, "params": resolved_params}

    # ------------------------------------------------------------------
    # verify 与产物
    # ------------------------------------------------------------------
    def _run_verify(self, ex: _Execution) -> bool:
        run = ex.run
        defn = ex.defn
        any_failed = False
        for spec in defn.verify:
            entry: dict[str, Any] = {
                "id": spec.id,
                "passed": False,
                "field": spec.until.field,
                "op": spec.until.op,
            }
            try:
                command_payload = substitute(spec.command, ex.ctx)
                if not isinstance(command_payload, dict):
                    raise StepFailure(
                        "invalid_command", "verify.command 必须是对象", retryable=False
                    )
                job = self._run_read_job(
                    command_payload,
                    full_id=f"verify:{spec.id}",
                    ex=ex,
                    state_obj=None,
                    idempotency_suffix="verify",
                    timeout_s=10.0,
                )
                entry["command_job_id"] = job.job_id
                if job.status != "succeeded":
                    failure = self._job_failure(job)
                    entry["error"] = failure.error()
                else:
                    result = dict(job.result or {})
                    actual = _get_field(result, spec.until.field)
                    expected = substitute(spec.until.value, ex.ctx)
                    entry["actual"] = None if actual is _MISSING else actual
                    entry["expected"] = expected
                    entry["tolerance"] = spec.until.tolerance
                    passed = compare_values(
                        spec.until.op, actual, expected, spec.until.tolerance
                    )
                    entry["passed"] = passed
                    if not passed:
                        entry["message"] = (
                            f"verify {spec.id} 失败：{spec.until.field} {spec.until.op} "
                            f"{expected!r}，实际 {entry['actual']!r}"
                        )
            except StepCanceled:
                raise
            except StepFailure as exc:
                if exc.code == "task_timeout" or exc.status == "timed_out":
                    raise
                entry["error"] = exc.error()
            except TemplateError as exc:
                entry["error"] = {"code": exc.code, "message": exc.message}
            with ex.lock:
                run.verify_results.append(entry)
                self._persist(run)
            if not entry.get("passed"):
                any_failed = True
            self._log(
                run,
                "task.verify",
                f"校验 {spec.id}：{'通过' if entry.get('passed') else '未通过'}",
                level="info" if entry.get("passed") else "warning",
                step_id=f"verify:{spec.id}",
                data=entry,
            )
        return any_failed

    def _find_step_state(self, run: TaskRun, step_id: str) -> TaskStepState | None:
        if not step_id:
            return None
        for step in reversed(run.steps):
            if step.id == step_id:
                return step
        target = _LOOP_INDEX_RE.sub(".", step_id)
        for step in reversed(run.steps):
            if _LOOP_INDEX_RE.sub(".", step.id) == target or step.id.endswith("." + step_id):
                return step
        return None

    def _collect_artifacts(
        self, defn: TaskDefinition, run: TaskRun, ctx: _Ctx
    ) -> list[dict[str, Any]]:
        artifacts: list[dict[str, Any]] = []
        for raw in defn.artifacts:
            try:
                declared = substitute(raw, ctx)
            except TemplateError:
                declared = dict(raw)
            if not isinstance(declared, dict):
                continue
            from_step = str(declared.get("from_step") or "")
            entry: dict[str, Any] = {
                "from_step": from_step,
                "type": str(declared.get("type") or ""),
                "name": str(declared.get("name") or ""),
                "available": False,
                "path": "",
            }
            step_state = self._find_step_state(run, from_step)
            result = step_state.result if step_state is not None else None
            if not isinstance(result, dict):
                entry["error"] = "from_step 未产生结果"
                artifacts.append(entry)
                continue
            path = str(result.get("path") or result.get("file") or "")
            entry.update(
                {
                    "available": bool(path),
                    "path": path,
                    "width": result.get("width"),
                    "height": result.get("height"),
                    "bytes": result.get("bytes"),
                    "ts": result.get("ts"),
                }
            )
            if not entry["name"] and path:
                entry["name"] = Path(path).name
            artifacts.append(entry)
        return artifacts

    def _build_outputs(self, run: TaskRun, ctx: _Ctx) -> dict[str, Any]:
        steps_out: dict[str, Any] = {}
        for step_id, entry in ctx.steps.items():
            if entry.get("status") == "succeeded" and entry.get("result") is not None:
                steps_out[step_id] = entry["result"]
        return {"steps": steps_out, "verify": list(run.verify_results)}

    # ------------------------------------------------------------------
    # 事件、日志、持久化
    # ------------------------------------------------------------------
    def _state_lock(self, run_id: str) -> threading.RLock:
        with self._lock:
            lock = self._state_locks.get(run_id)
            if lock is None:
                lock = threading.RLock()
                self._state_locks[run_id] = lock
            return lock

    def _publish(self, run: TaskRun, event: str, **extra: Any) -> None:
        data: dict[str, Any] = {
            "session_id": run.session_id,
            "task_run_id": run.run_id,
            "task_id": run.task_id,
            "task_name": run.task_name,
            "event": event,
            "status": run.status,
            "progress": run.progress,
        }
        data.update({key: value for key, value in extra.items() if value is not None})
        bus.publish("tasks", data)

    def _publish_step(self, run: TaskRun, event: str, state_obj: TaskStepState) -> None:
        data: dict[str, Any] = {
            "session_id": run.session_id,
            "task_run_id": run.run_id,
            "task_id": run.task_id,
            "task_name": run.task_name,
            "event": event,
            "status": run.status,
            "progress": run.progress,
            "step_id": state_obj.id,
            "step_status": state_obj.status,
            "step_type": state_obj.type,
        }
        if state_obj.command_job_id:
            data["command_job_id"] = state_obj.command_job_id
        if state_obj.result is not None:
            data["result"] = state_obj.result
        if state_obj.error is not None:
            data["error"] = state_obj.error
        bus.publish("tasks", data)

    def _publish_step_alias(
        self, run: TaskRun, event: str, state_obj: TaskStepState, **extra: Any
    ) -> None:
        data: dict[str, Any] = {
            "session_id": run.session_id,
            "task_run_id": run.run_id,
            "task_id": run.task_id,
            "task_name": run.task_name,
            "event": event,
            "status": run.status,
            "progress": run.progress,
            "step_id": state_obj.id,
            "step_status": state_obj.status,
            "step_type": state_obj.type,
        }
        if state_obj.command_job_id:
            data["command_job_id"] = state_obj.command_job_id
        data.update({key: value for key, value in extra.items() if value is not None})
        bus.publish("tasks", data)

    def _emit(
        self,
        run: TaskRun,
        event: str,
        message: str,
        *,
        level: str = "info",
        step_id: str = "",
        data: dict[str, Any] | None = None,
    ) -> None:
        payload = {
            "task_id": run.task_id,
            "task_run_id": run.run_id,
            "session_id": run.session_id,
            "status": run.status,
            **(data or {}),
        }
        emit_event(
            event,
            message,
            level=level,
            source="task",
            session_id=run.session_id,
            task_run_id=run.run_id,
            step_id=step_id or None,
            data=payload,
        )

    def _log(
        self,
        run: TaskRun,
        event: str,
        message: str,
        *,
        level: str = "info",
        step_id: str = "",
        data: dict[str, Any] | None = None,
    ) -> None:
        now = datetime.now().astimezone()
        record = {
            "ts": now.isoformat(timespec="milliseconds"),
            "event": event,
            "level": level,
            "message": message,
            "task_run_id": run.run_id,
            "task_id": run.task_id,
            "session_id": run.session_id,
            "step_id": step_id or None,
            "status": run.status,
            "data": data or {},
        }
        path = logs_dir() / "tasks" / f"{run.run_id}.jsonl"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass
        self._emit(run, event, message, level=level, step_id=step_id, data=data)

    def _persist(self, run: TaskRun) -> None:
        path = task_runs_dir() / f"{run.run_id}.json"
        tmp = path.with_suffix(".json.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(run.model_dump_json(indent=2), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _ensure_history_locked(self) -> None:
        if self._history_loaded:
            return
        self._history_loaded = True
        directory = task_runs_dir()
        if not directory.is_dir():
            return
        files = sorted(
            directory.glob("*.json"),
            key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
            reverse=True,
        )[: self.HISTORY_LIMIT]
        loaded: list[TaskRun] = []
        for path in files:
            try:
                run = TaskRun.model_validate_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            loaded.append(run)
        loaded.sort(key=lambda item: item.created_at)
        for run in loaded[-self.HISTORY_LIMIT :]:
            if run.run_id in self._runs:
                continue
            if run.status in _ACTIVE_RUN_STATUSES:
                run.status = "failed"
                run.finished_at = run.finished_at or time.time()
                run.error = {"code": "service_restarted", "message": "服务重启，运行中断"}
                self._persist(run)
            self._runs[run.run_id] = run
            self._order.append(run.run_id)


def created(run: TaskRun) -> float:
    return float(run.started_at or run.created_at or time.time())


#: 进程内单例。
task_runner = TaskRunner()
