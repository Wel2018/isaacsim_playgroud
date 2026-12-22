"""结构化事件日志：内存环形缓冲 + 按天 JSONL 落盘 + 过期清理。

业务事件（命令作业、任务步骤、世界控制、会话生命周期）统一通过
:func:`emit_event` 写入；``data/logs/service/service-YYYY-MM-DD.jsonl`` 一条一行，
字段见 :class:`~isaacsim_playgroud_service.domain.models.LogEvent`。
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import log_retention_days, logs_dir
from .events import bus
from .models import LogEvent, LogEventPage

_MAX_BUFFER = 10000
_CLEANUP_INTERVAL_S = 3600.0
_LEVEL_ORDER = {"debug": 10, "info": 20, "warning": 30, "error": 40, "critical": 50}


def _local_now() -> datetime:
    return datetime.now().astimezone()


def _event_path(when: datetime) -> Path:
    return logs_dir() / "service" / f"service-{when.strftime('%Y-%m-%d')}.jsonl"


class EventLogStore:
    """线程安全的事件日志存储与查询。"""

    def __init__(self, maxlen: int = _MAX_BUFFER) -> None:
        self._buffer: deque[LogEvent] = deque(maxlen=maxlen)
        self._lock = threading.RLock()
        self._last_cleanup = 0.0

    def emit(
        self,
        event: str,
        message: str = "",
        *,
        level: str = "info",
        source: str = "service",
        session_id: str | None = None,
        job_id: str | None = None,
        task_run_id: str | None = None,
        step_id: str | None = None,
        logger: str = "",
        data: dict[str, Any] | None = None,
    ) -> LogEvent:
        now = _local_now()
        ts = now.isoformat(timespec="milliseconds")
        level_value = level if level in _LEVEL_ORDER else "info"
        item = LogEvent(
            ts=ts,
            epoch_ms=int(now.timestamp() * 1000),
            level=level_value,  # type: ignore[arg-type]
            source=source,
            session_id=session_id,
            job_id=job_id,
            task_run_id=task_run_id,
            step_id=step_id,
            logger=logger or "isaacsim_playgroud_service",
            event=event,
            message=message,
            data=data or {},
        )
        with self._lock:
            self._buffer.append(item)
            self._write_file(item)
            self._maybe_cleanup()
        bus.publish("logs", item.model_dump(mode="json"))
        return item

    def _write_file(self, item: LogEvent) -> None:
        path = _event_path(datetime.fromtimestamp(item.epoch_ms / 1000).astimezone())
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(item.model_dump_json(exclude_none=True) + "\n")
        except OSError:
            pass

    def _maybe_cleanup(self) -> None:
        now = time.time()
        if now - self._last_cleanup < _CLEANUP_INTERVAL_S:
            return
        self._last_cleanup = now
        self.cleanup()

    def cleanup(self, now: float | None = None) -> list[str]:
        """删除超过保留天数的结构化日志文件，返回被删除的文件名。"""
        days = log_retention_days()
        cutoff = (now if now is not None else time.time()) - days * 86400.0
        directory = logs_dir() / "service"
        removed: list[str] = []
        if not directory.is_dir():
            return removed
        for path in directory.glob("service-*.jsonl"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    removed.append(path.name)
            except OSError:
                continue
        return removed

    def query(
        self,
        *,
        session_id: str | None = None,
        source: str | None = None,
        level: str | None = None,
        levels: list[str] | None = None,
        q: str | None = None,
        event: str | None = None,
        job_id: str | None = None,
        task_run_id: str | None = None,
        step_id: str | None = None,
        since_ms: int | None = None,
        until_ms: int | None = None,
        limit: int = 200,
        cursor: int = 0,
        order: str = "desc",
    ) -> LogEventPage:
        capped = max(1, min(int(limit), 1000))
        with self._lock:
            items = list(self._buffer)
        if not items and cursor == 0:
            items = self._load_recent_from_disk()
        allowed_levels: set[str] | None = None
        if levels:
            allowed_levels = {item for item in levels if item in _LEVEL_ORDER}
        elif level:
            normalized = level.lower()
            if normalized in _LEVEL_ORDER:
                threshold = _LEVEL_ORDER[normalized]
                allowed_levels = {
                    name for name, rank in _LEVEL_ORDER.items() if rank >= threshold
                }
        needle = (q or "").strip().lower()
        matched: list[LogEvent] = []
        for item in items:
            if session_id and item.session_id != session_id:
                continue
            if source and item.source != source:
                continue
            if allowed_levels is not None and item.level not in allowed_levels:
                continue
            if event and item.event != event:
                continue
            if job_id and item.job_id != job_id:
                continue
            if task_run_id and item.task_run_id != task_run_id:
                continue
            if step_id and item.step_id != step_id:
                continue
            if since_ms is not None and item.epoch_ms < since_ms:
                continue
            if until_ms is not None and item.epoch_ms > until_ms:
                continue
            if needle and needle not in (item.message + " " + item.event).lower():
                continue
            matched.append(item)
        matched.sort(key=lambda item: (item.epoch_ms, item.ts), reverse=(order != "asc"))
        total = len(matched)
        page_items = matched[cursor : cursor + capped]
        next_cursor = str(cursor + capped) if cursor + capped < total else None
        return LogEventPage(items=page_items, total=total, next_cursor=next_cursor)

    def _load_recent_from_disk(self) -> list[LogEvent]:
        directory = logs_dir() / "service"
        if not directory.is_dir():
            return []
        loaded: list[LogEvent] = []
        files = sorted(directory.glob("service-*.jsonl"), reverse=True)[:2]
        for path in files:
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in lines[-2000:]:
                if not line.strip():
                    continue
                try:
                    loaded.append(LogEvent.model_validate_json(line))
                except ValueError:
                    continue
        return loaded

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()


event_log = EventLogStore()


def emit_event(event: str, message: str = "", **kwargs: Any) -> LogEvent:
    """模块级快捷入口：写入结构化事件日志。"""
    return event_log.emit(event, message, **kwargs)


def query_events(**kwargs: Any) -> LogEventPage:
    return event_log.query(**kwargs)
