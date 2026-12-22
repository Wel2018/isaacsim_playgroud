"""SSE 单向流：进程日志尾随与状态/资产/遥测变更。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from ..domain.events import bus
from ..domain.store import _process_log_path

router = APIRouter()

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


def _frame(event: str, data: object) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.get("/sse/v1/logs")
async def sse_logs(session_id: str, request: Request) -> StreamingResponse:
    async def stream() -> AsyncIterator[str]:
        path = _process_log_path(session_id)
        offset = 0
        if path.exists():
            offset = path.stat().st_size
        while True:
            if await request.is_disconnected():
                return
            try:
                size = path.stat().st_size if path.exists() else 0
                if size > offset:
                    with path.open("r", encoding="utf-8", errors="replace") as handle:
                        handle.seek(offset)
                        chunk = handle.read()
                    offset = size
                    for line in chunk.splitlines():
                        yield _frame("line", {"session_id": session_id, "line": line})
                elif size < offset:
                    offset = 0
            except OSError:
                pass
            await asyncio.sleep(0.5)

    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("/sse/v1/state")
async def sse_state(request: Request, session_id: str = "") -> StreamingResponse:
    topics = ("status", "assets", "frames", "live", "commands", "preview")
    queue = bus.subscribe(*topics)

    async def stream() -> AsyncIterator[str]:
        try:
            yield _frame("ready", {"session_id": session_id})
            while True:
                if await request.is_disconnected():
                    return
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=10.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                data = message.get("data") or {}
                if session_id and data.get("session_id") not in (None, session_id):
                    continue
                yield _frame(message.get("topic", "state"), data)
        finally:
            bus.unsubscribe(queue, *topics)

    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)
