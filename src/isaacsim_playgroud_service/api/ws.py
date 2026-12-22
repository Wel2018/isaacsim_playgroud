"""WebSocket 双向通道：UI 下发控制并订阅遥测，Kit 接收命令并回报帧/资产/心跳/作业状态。"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from ..domain.commands import command_service
from ..domain.events import bus
from ..domain.lifecycle import _PHASE_BY_COMMAND
from ..domain.store import _LiveLease, frames, state
from ..domain import preview

router = APIRouter()

UI_TOPICS = ("status", "assets", "frames", "logs", "commands", "tasks", "live", "preview")
KIT_TOPICS = ("commands", "status", "live", "preview", "viewport")

KIT_REPORT_EVENTS = {
    "command.accepted",
    "command.started",
    "command.progress",
    "command.completed",
    "command.failed",
    "command.canceled",
}


async def _submit_ui_command(
    sid: str,
    payload: dict[str, Any],
    request_id: Any,
    websocket: WebSocket,
) -> None:
    command_id = str(payload.get("command_id", ""))
    inline = payload.get("command")
    if not command_id and not isinstance(inline, dict):
        await websocket.send_json({
            "type": "command.ack", "request_id": request_id,
            "status": "rejected", "message": "missing command_id or command",
        })
        return
    try:
        job = command_service.submit(
            sid,
            command_id=command_id or None,
            command=inline if isinstance(inline, dict) else None,
            timeout_s=payload.get("timeout_s"),
            idempotency_key=payload.get("idempotency_key"),
            source={"client": "ws"},
            require_online=False,
        )
    except HTTPException as exc:
        await websocket.send_json({
            "type": "command.ack", "request_id": request_id,
            "status": "rejected", "message": str(exc.detail),
        })
        return
    await websocket.send_json({
        "type": "command.ack", "request_id": request_id, "status": "accepted",
        "job_id": job.job_id, "command_id": job.command_id or command_id,
    })


async def _handle_world_control(
    sid: str,
    payload: dict[str, Any],
    request_id: Any,
    websocket: WebSocket,
) -> None:
    command = str(payload.get("command", ""))
    if command not in _PHASE_BY_COMMAND:
        await websocket.send_json({
            "type": "command.ack", "request_id": request_id,
            "status": "rejected", "message": "unknown world command",
        })
        return
    job_id = ""
    if sid:
        job = None
        try:
            job = command_service.submit(
                sid,
                command={
                    "kind": f"world.{command}",
                    "params": {
                        "frames": max(1, int(payload.get("frames") or 1)),
                        **({"scene_usd": str(payload.get("scene") or "")} if command == "load_scene" and payload.get("scene") else {}),
                    },
                },
                source={"client": "ws.world"},
                require_online=False,
            )
        except HTTPException:
            job = None
        if job is not None:
            job_id = job.job_id
        rt = state.runtime(sid)
        with state._lock:
            rt.phase = _PHASE_BY_COMMAND[command]
            rt.message = command
        bus.publish("status", {"session_id": sid, "phase": rt.phase, "command": command})
    await websocket.send_json({
        "type": "command.ack", "request_id": request_id,
        "status": "accepted", "command": command, "job_id": job_id,
    })


@router.websocket("/ws/v1/service")
async def service_socket(websocket: WebSocket, role: str = "ui", session_id: str = "") -> None:
    await websocket.accept()
    topics = KIT_TOPICS if role == "kit" else UI_TOPICS
    queue = bus.subscribe(*topics)
    await websocket.send_json({
        "type": "hello", "role": role, "session_id": session_id, "ts": time.time(),
    })
    if role == "kit" and session_id:
        command_service.kit_connected(session_id)
        # Kit 连入（含断线重连）时立即下发当前推流帧率，保证与网页端选择一致。
        queue.put_nowait({
            "topic": "preview",
            "data": {"session_id": session_id, "fps": preview.get_fps(session_id)},
        })

    async def sender() -> None:
        while True:
            message = await queue.get()
            data = message.get("data") or {}
            if session_id and data.get("session_id") not in (None, session_id):
                continue
            await websocket.send_json(message)

    async def receiver() -> None:
        while True:
            raw = await websocket.receive_text()
            try:
                request: dict[str, Any] = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "message": "invalid json"})
                continue
            kind = str(request.get("type", ""))
            request_id = request.get("request_id")
            sid = str(request.get("session_id") or session_id)
            payload = request.get("payload") or {}

            if kind == "ping":
                await websocket.send_json({"type": "pong", "request_id": request_id, "ts": time.time()})
            elif kind == "command.request" and role == "ui":
                await _submit_ui_command(sid, payload, request_id, websocket)
            elif kind == "world.control" and role == "ui":
                await _handle_world_control(sid, payload, request_id, websocket)
            elif kind == "viewport.control" and role == "ui":
                if sid and isinstance(payload, dict):
                    action = str(payload.get("action") or "").strip().lower()
                    data: dict[str, Any] = {"session_id": sid, "action": action}
                    if action in {"orbit", "pan"}:
                        for key in ("dx", "dy"):
                            value = payload.get(key)
                            if isinstance(value, (int, float)) and not isinstance(value, bool):
                                data[key] = max(-600.0, min(600.0, float(value)))
                        if "dx" in data or "dy" in data:
                            bus.publish("viewport", data)
                    elif action == "zoom":
                        value = payload.get("delta")
                        if isinstance(value, (int, float)) and not isinstance(value, bool):
                            data["delta"] = max(-10.0, min(10.0, float(value)))
                            bus.publish("viewport", data)
            elif kind == "telemetry.frame" and role == "kit":
                import base64

                camera = str(payload.get("camera", ""))
                encoded = str(payload.get("jpeg", ""))
                if sid and camera and encoded:
                    try:
                        frames.put(sid, camera, base64.b64decode(encoded, validate=True))
                        bus.publish("frames", {"session_id": sid, "camera": camera})
                    except (ValueError, TypeError):
                        pass
            elif kind == "telemetry.assets" and role == "kit":
                if sid:
                    rt = state.runtime(sid)
                    with state._lock:
                        rt.live_assets = list(payload.get("assets") or [])
                        rt.assets_reported_at = time.time()
                    bus.publish("assets", {"session_id": sid})
            elif kind == "heartbeat" and role == "kit":
                if sid:
                    lease = _LiveLease(
                        session_id=sid,
                        pid=int(payload["pid"]) if payload.get("pid") else None,
                        host=str(payload.get("host", "")),
                        mode=str(payload.get("mode", "external")),
                        cameras=list(payload.get("cameras") or []),
                        last_seen=time.time(),
                    )
                    state.touch_live(lease)
                    if "supports_ws_dispatch" in payload or "protocol" in payload:
                        command_service.kit_capabilities(
                            sid,
                            supports_ws_dispatch=bool(payload.get("supports_ws_dispatch")),
                        )
                    bus.publish("live", {"session_id": sid, "live": True})
            elif kind == "heartbeat.off" and role == "kit":
                if sid:
                    state.drop_live(sid)
                    command_service.kit_disconnected(sid)
                    bus.publish("live", {"session_id": sid, "live": False})
            elif kind in KIT_REPORT_EVENTS and role == "kit":
                job_id = str(payload.get("job_id", ""))
                event = kind.split(".", 1)[1]
                if job_id:
                    try:
                        command_service.report(
                            job_id,
                            event,
                            progress=payload.get("progress"),
                            message=payload.get("message", ""),
                            result=payload.get("result"),
                            error=payload.get("error"),
                        )
                    except HTTPException:
                        pass
            else:
                await websocket.send_json({
                    "type": "error", "request_id": request_id,
                    "message": f"unsupported type: {kind}",
                })

    try:
        await asyncio.gather(sender(), receiver())
    except WebSocketDisconnect:
        pass
    finally:
        bus.unsubscribe(queue, *topics)
        if role == "kit" and session_id:
            command_service.kit_disconnected(session_id)
