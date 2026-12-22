"""命令作业服务：排队、派发（WS 优先 / HTTP 轮询回退）、状态机、取消/超时/幂等与历史。

服务端是命令状态的唯一事实来源：
- 同一会话同一时刻最多一个“独占”作业（除 get_catalog().control_kinds 外）在途，与 Kit 串行执行模型一致；
- 新 Kit 通过 WS 声明 ``supports_ws_dispatch``，服务端直接下发 ``commands`` 事件（``event=dispatched``）；
  旧 Kit 仍走 ``GET /api/v1/runtime/command`` 轮询；
- Kit 通过 WS ``command.accepted/started/progress/completed/failed/canceled`` 或
  ``POST /api/v1/commands/jobs/{job_id}/report`` 回执；
- 超时/取消由 ``tick()`` 推进（lifespan 后台任务与各 API 入口都会触发）。
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime
from typing import Any

from fastapi import HTTPException

from ...config import logs_dir
from ..event_log import emit_event
from ..events import bus
from ..models import (
    TERMINAL_JOB_STATUSES,
    CommandJob,
    CommandJobList,
    CommandReportRequest,
    SessionConfig,
)
from ..store import state
from .catalog import (
    CommandValidationError,
    catalog_payload,
    default_timeout,
    get_catalog,
    normalize_command,
    resolve_spec,
    session_command_library,
)

_ACTIVE_STATUSES = frozenset({"dispatching", "running", "canceling"})
_HISTORY_LIMIT = 500


def _job_copy(job: CommandJob) -> CommandJob:
    return job.model_copy(deep=True)


class CommandService:
    """原子命令作业管理器（进程内单例）。"""

    #: 派发后等待 Kit 确认（accepted/started）的租约；WS 下发未确认时最多重发 2 次。
    DISPATCH_LEASE_S = 5.0
    #: 取消请求发出后等待 Kit 确认的宽限期。
    CANCEL_GRACE_S = 3.0
    #: 内存保留的历史作业条数。
    HISTORY_LIMIT = _HISTORY_LIMIT

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: dict[str, CommandJob] = {}
        self._order: list[str] = []
        self._queues: dict[str, deque[str]] = defaultdict(deque)
        self._active: dict[str, str] = {}
        self._idempotency: dict[str, str] = {}
        self._accepted: set[str] = set()
        self._cancel_requested_at: dict[str, float] = {}
        self._disconnected_at: dict[str, float] = {}
        self._waiters: dict[str, threading.Event] = {}
        self._ws_connected: set[str] = set()
        self._ws_support: dict[str, bool] = {}
        self._history_loaded = False

    # ------------------------------------------------------------------
    # 提交与派发
    # ------------------------------------------------------------------
    def submit(
        self,
        session_id: str,
        *,
        command_id: str | None = None,
        command: dict[str, Any] | None = None,
        overrides: dict[str, Any] | None = None,
        timeout_s: float | None = None,
        idempotency_key: str | None = None,
        source: dict[str, Any] | None = None,
        require_online: bool = True,
    ) -> CommandJob:
        cfg = state.get(session_id)
        if require_online and not state.runtime_view(session_id)[0]:
            raise HTTPException(status_code=409, detail="仿真器未运行，无法下发控制命令")

        normalized, resolved_id = self._resolve_command(
            cfg, command_id=command_id, command=command, overrides=overrides or {}
        )
        spec = resolve_spec(normalized["kind"])
        effective_timeout = float(
            timeout_s
            or normalized.get("timeout_s")
            or default_timeout(spec, normalized)
        )
        if effective_timeout <= 0:
            raise HTTPException(status_code=422, detail="timeout_s 必须大于 0")

        with self._lock:
            self._ensure_history_locked()
            if idempotency_key:
                existing_id = self._idempotency.get(idempotency_key)
                if existing_id and existing_id in self._jobs:
                    return _job_copy(self._jobs[existing_id])
            job_id = f"cmd_{uuid.uuid4().hex[:12]}"
            now = time.time()
            job = CommandJob(
                job_id=job_id,
                session_id=session_id,
                command_id=resolved_id,
                kind=normalized["kind"],
                target=str(normalized.get("target") or ""),
                status="queued",
                command=normalized,
                source=dict(source or {}),
                submitted_at=now,
                timeout_s=effective_timeout,
            )
            self._jobs[job_id] = job
            self._order.append(job_id)
            self._trim_history_locked()
            if idempotency_key:
                self._idempotency[idempotency_key] = job_id
            self._waiters[job_id] = threading.Event()
            if job.kind in get_catalog().control_kinds:
                self._queues[session_id].appendleft(job_id)
            else:
                self._queues[session_id].append(job_id)
            self._publish_locked(job, "queued", queue_position=self._queue_position_locked(session_id, job_id))
            self._emit_locked(job, "queued", "info", f"命令入队：{job.kind} {job.target}".strip())
            if job.kind in get_catalog().interrupt_kinds:
                active_id = self._active.get(session_id)
                active_job = self._jobs.get(active_id) if active_id else None
                if active_job is not None and active_job.status in _ACTIVE_STATUSES:
                    self._cancel_locked(active_job, "interrupted_by_" + job.kind.replace(".", "_"))
            self._dispatch_locked(session_id)
            return _job_copy(job)

    def _resolve_command(
        self,
        cfg: SessionConfig,
        *,
        command_id: str | None,
        command: dict[str, Any] | None,
        overrides: dict[str, Any],
    ) -> tuple[dict[str, Any], str]:
        raw: dict[str, Any]
        resolved_id = ""
        if command_id:
            matched = next((item for item in cfg.commands if item.id == command_id), None)
            if matched is None:
                raise HTTPException(status_code=404, detail=f"未知控制命令: {command_id}")
            raw = matched.model_dump()
            resolved_id = command_id
            if overrides:
                raw.update(overrides)
                if "params" in overrides and isinstance(overrides["params"], dict):
                    merged_params = dict(matched.params)
                    merged_params.update(overrides["params"])
                    raw["params"] = merged_params
        elif command is not None:
            raw = dict(command)
            resolved_id = str(raw.get("id") or raw.get("command_id") or "")
            if overrides:
                raw.update(overrides)
        else:
            raise HTTPException(status_code=422, detail="缺少 command_id 或 command")
        try:
            normalized = normalize_command(raw)
        except CommandValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail={"code": exc.code, "message": exc.message, "detail": exc.detail},
            ) from exc
        return normalized, resolved_id

    def _dispatch_locked(self, session_id: str) -> CommandJob | None:
        if not (session_id in self._ws_connected and self._ws_support.get(session_id)):
            return None
        queue = self._queues.get(session_id)
        if not queue:
            return None
        active_id = self._active.get(session_id)
        active_job = self._jobs.get(active_id) if active_id else None
        active_busy = active_job is not None and active_job.status in _ACTIVE_STATUSES
        while queue:
            head = self._jobs.get(queue[0])
            if head is None or head.status != "queued":
                queue.popleft()
                continue
            if active_busy and head.kind not in get_catalog().control_kinds:
                return None
            queue.popleft()
            now = time.time()
            head.status = "dispatching"
            head.delivery = "ws"
            head.dispatched_at = now
            head.attempts += 1
            head.message = "已派发，等待 Kit 接收"
            if head.kind not in get_catalog().control_kinds:
                self._active[session_id] = head.job_id
            self._publish_locked(head, "dispatched", delivery="ws", command=head.command)
            self._emit_locked(
                head,
                "dispatched",
                "info",
                f"命令派发（WS）：{head.kind} -> {head.session_id}",
            )
            return head
        return None

    def poll_next(self, session_id: str) -> CommandJob | None:
        """Kit HTTP 轮询入口：取出下一条待执行作业（WS 下发可用时返回 None）。"""
        self.tick()
        with self._lock:
            if session_id in self._ws_connected and self._ws_support.get(session_id):
                return None
            queue = self._queues.get(session_id)
            if not queue:
                return None
            active_id = self._active.get(session_id)
            active_job = self._jobs.get(active_id) if active_id else None
            if active_job is not None and active_job.status in _ACTIVE_STATUSES:
                return None
            while queue:
                head = self._jobs.get(queue[0])
                if head is None or head.status != "queued":
                    queue.popleft()
                    continue
                break
            if not queue:
                return None
            job = self._jobs[queue.popleft()]
            now = time.time()
            job.status = "dispatching"
            job.delivery = "polling"
            job.dispatched_at = now
            job.attempts += 1
            job.message = "已由 Kit 轮询取出"
            if job.kind not in get_catalog().control_kinds:
                self._active[session_id] = job.job_id
            self._publish_locked(job, "dispatched", delivery="polling", command=job.command)
            self._emit_locked(
                job, "dispatched", "info", f"命令派发（轮询）：{job.kind} -> {job.session_id}"
            )
            return _job_copy(job)

    # ------------------------------------------------------------------
    # Kit 回执
    # ------------------------------------------------------------------
    def report(self, job_id: str, event: str, **fields: Any) -> CommandJob:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise HTTPException(status_code=404, detail=f"未知命令作业: {job_id}")
            if event == "accepted":
                if job.status == "dispatching":
                    self._accepted.add(job_id)
                    job.dispatched_at = time.time()
                    job.message = str(fields.get("message") or "Kit 已接收")
                return _job_copy(job)
            if event == "started":
                if job.status == "dispatching":
                    job.status = "running"
                    job.started_at = time.time()
                    job.message = str(fields.get("message") or "执行中")
                    self._publish_locked(job, "started")
                    self._emit_locked(job, "started", "info", f"命令开始：{job.kind}")
                return _job_copy(job)
            if event == "progress":
                if job.status in {"dispatching", "running"}:
                    progress = fields.get("progress")
                    if isinstance(progress, (int, float)) and not isinstance(progress, bool):
                        job.progress = max(0.0, min(1.0, float(progress)))
                    if fields.get("message"):
                        job.message = str(fields["message"])
                    self._publish_locked(job, "progress")
                return _job_copy(job)
            if event == "completed":
                if job.status in TERMINAL_JOB_STATUSES:
                    return _job_copy(job)
                if job.status == "canceling":
                    self._finish_locked(job, "canceled", message="取消请求已受理（Kit 完成前已取消）")
                else:
                    result = fields.get("result")
                    self._finish_locked(
                        job,
                        "succeeded",
                        result=result if isinstance(result, dict) else None,
                        message=str(fields.get("message") or "执行完成"),
                    )
                return _job_copy(job)
            if event == "failed":
                if job.status in TERMINAL_JOB_STATUSES:
                    return _job_copy(job)
                raw_error = fields.get("error")
                error = (
                    dict(raw_error)
                    if isinstance(raw_error, dict)
                    else {"code": "kit_error", "message": str(fields.get("message") or "执行失败")}
                )
                error.setdefault("code", "kit_error")
                error.setdefault("message", str(fields.get("message") or "执行失败"))
                self._finish_locked(job, "failed", error=error)
                return _job_copy(job)
            if event == "canceled":
                if job.status in TERMINAL_JOB_STATUSES:
                    return _job_copy(job)
                self._finish_locked(
                    job, "canceled", message=str(fields.get("message") or "已取消")
                )
                return _job_copy(job)
            raise HTTPException(status_code=422, detail=f"不支持的回执事件: {event}")

    def report_request(self, job_id: str, request: CommandReportRequest) -> CommandJob:
        return self.report(
            job_id,
            request.event,
            progress=request.progress,
            message=request.message,
            result=request.result,
            error=request.error,
        )

    # ------------------------------------------------------------------
    # 取消 / 超时 / 周期推进
    # ------------------------------------------------------------------
    def cancel(self, job_id: str, reason: str = "user_cancel") -> CommandJob:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise HTTPException(status_code=404, detail=f"未知命令作业: {job_id}")
            if job.status in TERMINAL_JOB_STATUSES:
                return _job_copy(job)
            self._cancel_locked(job, reason)
            return _job_copy(job)

    def _cancel_locked(self, job: CommandJob, reason: str) -> None:
        if job.status in TERMINAL_JOB_STATUSES:
            return
        if job.status == "queued":
            self._remove_from_queue_locked(job.session_id, job.job_id)
            self._finish_locked(job, "canceled", message=f"已取消（{reason}）")
            return
        if job.status == "canceling":
            return
        job.status = "canceling"
        job.message = f"正在取消（{reason}）"
        self._cancel_requested_at[job.job_id] = time.time()
        self._publish_locked(job, "cancel", reason=reason, command=job.command)
        self._emit_locked(job, "cancel_requested", "info", f"请求取消命令：{job.kind}（{reason}）")

    def tick(self, now: float | None = None) -> list[str]:
        """推进超时/租约/取消宽限；返回本次发生状态迁移的 job_id 列表。"""
        current = time.time() if now is None else now
        changed: list[str] = []
        with self._lock:
            for job in list(self._jobs.values()):
                status = job.status
                if status in TERMINAL_JOB_STATUSES:
                    continue
                session_id = job.session_id
                connected = session_id in self._ws_connected
                if status == "dispatching":
                    if job.job_id in self._accepted:
                        reference = job.dispatched_at or current
                        if current - reference > job.timeout_s:
                            self._timeout_locked(job, "等待 Kit 开始执行超时")
                            changed.append(job.job_id)
                        continue
                    if job.delivery == "ws" and not connected:
                        disconnected_at = self._disconnected_at.setdefault(session_id, current)
                        if current - disconnected_at > self.DISPATCH_LEASE_S:
                            self._fail_locked(
                                job, "kit_disconnected", "Kit 连接已断开，命令未开始执行"
                            )
                            changed.append(job.job_id)
                        continue
                    elapsed = current - (job.dispatched_at or current)
                    if elapsed <= self.DISPATCH_LEASE_S:
                        continue
                    if job.delivery == "ws" and job.attempts < 3:
                        job.dispatched_at = current
                        job.attempts += 1
                        self._publish_locked(job, "dispatched", delivery="ws", command=job.command)
                    elif job.delivery == "polling" and not self._ws_support.get(session_id):
                        self._fail_locked(
                            job,
                            "kit_version_unsupported",
                            "旧版 Kit 不回报作业结果，请升级 Kit 扩展或检查会话心跳协议版本",
                        )
                        changed.append(job.job_id)
                    else:
                        self._fail_locked(job, "dispatch_timeout", "命令派发超时（Kit 未确认）")
                        changed.append(job.job_id)
                elif status == "running":
                    started = job.started_at or current
                    if current - started > job.timeout_s:
                        self._timeout_locked(job, f"命令执行超过 timeout_s={job.timeout_s:g}")
                        changed.append(job.job_id)
                    elif job.delivery == "ws" and not connected:
                        disconnected_at = self._disconnected_at.setdefault(session_id, current)
                        if current - disconnected_at > self.DISPATCH_LEASE_S:
                            self._fail_locked(job, "kit_disconnected", "Kit 连接已断开")
                            changed.append(job.job_id)
                elif status == "canceling":
                    since = self._cancel_requested_at.get(job.job_id, current)
                    if current - since > self.CANCEL_GRACE_S:
                        self._finish_locked(
                            job,
                            "canceled",
                            message="取消超时（未收到 Kit 确认）",
                            extra={"cancel_timeout": True},
                        )
                        changed.append(job.job_id)
            for session_id in list(self._disconnected_at):
                if session_id in self._ws_connected:
                    self._disconnected_at.pop(session_id, None)
        return changed

    def _timeout_locked(self, job: CommandJob, message: str) -> None:
        if job.status in TERMINAL_JOB_STATUSES:
            return
        self._publish_locked(job, "cancel", reason="timeout", command=job.command)
        self._finish_locked(
            job,
            "timed_out",
            error={"code": "timeout", "message": message},
            message=message,
        )

    def _fail_locked(self, job: CommandJob, code: str, message: str) -> None:
        if job.status in TERMINAL_JOB_STATUSES:
            return
        self._finish_locked(job, "failed", error={"code": code, "message": message}, message=message)

    def _finish_locked(
        self,
        job: CommandJob,
        status: str,
        *,
        result: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
        message: str = "",
        extra: dict[str, Any] | None = None,
        dispatch_next: bool = True,
    ) -> None:
        if job.status in TERMINAL_JOB_STATUSES:
            return
        job.status = status  # type: ignore[assignment]
        job.finished_at = time.time()
        if result is not None:
            job.result = result
        if error is not None:
            job.error = error
        if message:
            job.message = message
        if status == "succeeded":
            job.progress = 1.0
        if self._active.get(job.session_id) == job.job_id:
            self._active.pop(job.session_id, None)
        self._cancel_requested_at.pop(job.job_id, None)
        self._accepted.discard(job.job_id)
        self._persist_locked(job)
        waiter = self._waiters.get(job.job_id)
        if waiter is not None:
            waiter.set()
        level = "info" if status == "succeeded" else "error" if status == "failed" else "warning"
        self._emit_locked(job, status, level, f"命令{status}：{job.kind} {job.message}".strip(), extra=extra)
        self._publish_locked(job, status, **(extra or {}))
        if dispatch_next:
            self._dispatch_locked(job.session_id)

    # ------------------------------------------------------------------
    # Kit 连接与能力
    # ------------------------------------------------------------------
    def kit_connected(self, session_id: str) -> None:
        with self._lock:
            self._ws_connected.add(session_id)
            self._disconnected_at.pop(session_id, None)

    def kit_capabilities(self, session_id: str, *, supports_ws_dispatch: bool) -> None:
        with self._lock:
            self._ws_connected.add(session_id)
            self._ws_support[session_id] = bool(supports_ws_dispatch)
            self._disconnected_at.pop(session_id, None)
            self._dispatch_locked(session_id)

    def kit_disconnected(self, session_id: str) -> None:
        with self._lock:
            self._ws_connected.discard(session_id)
            self._disconnected_at[session_id] = time.time()

    def kit_online(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._ws_connected

    def supports_ws_dispatch(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._ws_connected and bool(self._ws_support.get(session_id))

    def on_session_restart(self, session_id: str, reason: str = "session_restarted") -> list[str]:
        """会话重启/停止时清理未完成作业（避免旧命令在新会话中重放）。"""
        canceled: list[str] = []
        with self._lock:
            queue = self._queues.pop(session_id, None)
            if queue:
                while queue:
                    job = self._jobs.get(queue.popleft())
                    if job is not None and job.status == "queued":
                        self._finish_locked(
                            job, "canceled", message=reason, dispatch_next=False
                        )
                        canceled.append(job.job_id)
            for job in list(self._jobs.values()):
                if job.session_id != session_id or job.status in TERMINAL_JOB_STATUSES:
                    continue
                self._finish_locked(job, "canceled", message=reason, dispatch_next=False)
                canceled.append(job.job_id)
            self._active.pop(session_id, None)
        return canceled

    # ------------------------------------------------------------------
    # 查询与等待
    # ------------------------------------------------------------------
    def get_job(self, job_id: str) -> CommandJob:
        self.tick()
        with self._lock:
            self._ensure_history_locked()
            job = self._jobs.get(job_id)
            if job is None:
                raise HTTPException(status_code=404, detail=f"未知命令作业: {job_id}")
            return _job_copy(job)

    def wait_job(self, job_id: str, timeout: float | None = None) -> CommandJob:
        deadline = None if timeout is None else time.time() + max(0.0, timeout)
        while True:
            self.tick()
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    raise HTTPException(status_code=404, detail=f"未知命令作业: {job_id}")
                if job.status in TERMINAL_JOB_STATUSES:
                    return _job_copy(job)
                waiter = self._waiters.get(job_id)
            if deadline is not None and time.time() >= deadline:
                return _job_copy(job)
            wait = 0.05 if deadline is None else max(0.0, min(0.05, deadline - time.time()))
            if waiter is not None:
                waiter.wait(wait)
            elif wait > 0:
                time.sleep(wait)

    def list_jobs(
        self,
        session_id: str | None = None,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> list[CommandJob]:
        self.tick()
        capped = max(1, min(int(limit), 500))
        with self._lock:
            self._ensure_history_locked()
            items = [
                _job_copy(self._jobs[job_id])
                for job_id in reversed(self._order)
                if job_id in self._jobs
                and (not session_id or self._jobs[job_id].session_id == session_id)
                and (not status or self._jobs[job_id].status == status)
            ]
        return items[:capped]

    def queue_view(self, session_id: str) -> CommandJobList:
        self.tick()
        with self._lock:
            items: list[CommandJob] = []
            seen: set[str] = set()
            active_id = self._active.get(session_id)
            active = self._jobs.get(active_id) if active_id else None
            if active is not None and active.status in _ACTIVE_STATUSES:
                items.append(_job_copy(active))
                seen.add(active.job_id)
            for job in self._jobs.values():
                if (
                    job.session_id == session_id
                    and job.kind in get_catalog().control_kinds
                    and job.status in _ACTIVE_STATUSES
                    and job.job_id not in seen
                ):
                    items.append(_job_copy(job))
                    seen.add(job.job_id)
            queue = self._queues.get(session_id) or deque()
            position = 1
            for job_id in list(queue):
                job = self._jobs.get(job_id)
                if job is None or job.status != "queued":
                    continue
                copy = _job_copy(job)
                copy.queue_position = position
                position += 1
                items.append(copy)
            return CommandJobList(session_id=session_id, items=items, active_job_id=active_id)

    def library(self, session_id: str) -> dict[str, Any]:
        cfg = state.get(session_id)
        return {
            "session_id": session_id,
            "commands": session_command_library(cfg.commands),
        }

    def catalog(self) -> dict[str, Any]:
        return catalog_payload()

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------
    def _remove_from_queue_locked(self, session_id: str, job_id: str) -> None:
        queue = self._queues.get(session_id)
        if not queue:
            return
        try:
            queue.remove(job_id)
        except ValueError:
            pass

    def _queue_position_locked(self, session_id: str, job_id: str) -> int | None:
        queue = self._queues.get(session_id)
        if not queue:
            return None
        try:
            return list(queue).index(job_id) + 1
        except ValueError:
            return None

    def _publish_locked(self, job: CommandJob, event: str, **extra: Any) -> None:
        data: dict[str, Any] = {
            "session_id": job.session_id,
            "job_id": job.job_id,
            "command_id": job.command_id,
            "kind": job.kind,
            "target": job.target,
            "event": event,
            "status": job.status,
            "progress": job.progress,
            "timeout_s": job.timeout_s,
        }
        if job.result is not None:
            data["result"] = job.result
        if job.error is not None:
            data["error"] = job.error
        if job.message:
            data["message"] = job.message
        data.update(extra)
        bus.publish("commands", data)

    def _emit_locked(
        self,
        job: CommandJob,
        event: str,
        level: str,
        message: str,
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        data: dict[str, Any] = {
            "command_id": job.command_id,
            "kind": job.kind,
            "target": job.target,
            "status": job.status,
            "timeout_s": job.timeout_s,
            "attempts": job.attempts,
        }
        if job.result is not None:
            data["result_summary"] = job.result
        if job.error is not None:
            data["error"] = job.error
        if job.command:
            data["command"] = job.command
        if extra:
            data.update(extra)
        emit_event(
            f"command.{event}",
            message,
            level=level,
            source="command",
            session_id=job.session_id,
            job_id=job.job_id,
            task_run_id=str((job.source or {}).get("task_run_id") or "") or None,
            step_id=str((job.source or {}).get("step_id") or "") or None,
            data=data,
        )

    def _persist_locked(self, job: CommandJob) -> None:
        path = logs_dir() / "commands" / f"jobs-{datetime.now().astimezone().strftime('%Y-%m-%d')}.jsonl"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(job.model_dump_json() + "\n")
        except OSError:
            pass

    def _trim_history_locked(self) -> None:
        while len(self._order) > self.HISTORY_LIMIT * 2:
            old_id = self._order[0]
            job = self._jobs.get(old_id)
            if job is not None and job.status not in TERMINAL_JOB_STATUSES:
                break
            self._order.pop(0)
            self._jobs.pop(old_id, None)
            self._waiters.pop(old_id, None)

    def _ensure_history_locked(self) -> None:
        if self._history_loaded:
            return
        self._history_loaded = True
        directory = logs_dir() / "commands"
        if not directory.is_dir():
            return
        files = sorted(directory.glob("jobs-*.jsonl"), reverse=True)[:2]
        loaded: list[CommandJob] = []
        for path in files:
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in lines[-300:]:
                if not line.strip():
                    continue
                try:
                    loaded.append(CommandJob.model_validate_json(line))
                except ValueError:
                    continue
        loaded.sort(key=lambda item: item.submitted_at)
        for job in loaded[-self.HISTORY_LIMIT :]:
            if job.job_id in self._jobs:
                continue
            self._jobs[job.job_id] = job
            self._order.append(job.job_id)
            event = self._waiters.get(job.job_id)
            if event is not None:
                event.set()

    def clear(self) -> None:
        """清空内存状态（测试与维护用）。"""
        with self._lock:
            self._jobs.clear()
            self._order.clear()
            self._queues.clear()
            self._active.clear()
            self._idempotency.clear()
            self._accepted.clear()
            self._cancel_requested_at.clear()
            self._disconnected_at.clear()
            self._waiters.clear()
            self._ws_connected.clear()
            self._ws_support.clear()
            self._history_loaded = False


command_service = CommandService()
