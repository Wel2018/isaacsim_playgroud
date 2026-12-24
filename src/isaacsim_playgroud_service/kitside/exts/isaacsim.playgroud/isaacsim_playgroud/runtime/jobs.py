# -*- coding: utf-8 -*-
"""作业编排：WS 命令/取消接收、命令轮询、活动作业状态机、进度与结果回报。"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
from typing import Any


from ..commands.errors import CommandError
from ..commands.parsing import vector_values as _vector
from .constants import (
    LOGGER,
    CONTROL_KINDS,
    INTERRUPT_KINDS,
    JOB_PROGRESS_INTERVAL_S,
    JOB_PROGRESS_MIN_DELTA,
    JOB_REPORT_TIMEOUT_S,
    COMMAND_POLL_INTERVAL_S,
    COMMAND_POLL_TIMEOUT_S,
)
from .host import RuntimeHost


class JobMixin(RuntimeHost):
    """命令与作业生命周期 Mixin：接收命令、维护 pending/active job、取消与结果汇总。"""

    # ------------------------------------------------------------------
    # 场景控制命令（机械臂路径规划 / 物体移动 / 物体掉落）
    # ------------------------------------------------------------------
    def _is_busy(self) -> bool:
        """机械臂/夹爪/物体动画尚未结束时，后续命令留在服务队列中按顺序执行。"""
        return (
            self._arm_motion is not None
            or self._gripper_motion is not None
            or self._pending_gripper_close_at is not None
            or bool(self._motions)
            or bool(self._falls)
        )

    def _on_ws_command(self, data: dict[str, Any]) -> None:
        """WS 下发命令（commands.dispatched）→ 入本地待执行队列（WS 线程回调）。"""
        command = data.get("command")
        if not isinstance(command, dict):
            return
        job_id = str(data.get("job_id") or "")
        entry = {
            "job_id": job_id,
            "command": dict(command),
            "timeout_s": data.get("timeout_s"),
        }
        with self._command_lock:
            if job_id and (
                (self._active_job is not None and self._active_job.get("job_id") == job_id)
                or any(item.get("job_id") == job_id for item in self._pending_commands)
            ):
                return
            self._pending_commands.append(entry)

    def _on_ws_cancel(self, data: dict[str, Any]) -> None:
        """WS 取消/超时通知 → 记录待取消作业 id，由仿真主循环下一帧处理。"""
        job_id = str(data.get("job_id") or "")
        if not job_id:
            return
        reason = str(data.get("reason") or "cancel")
        with self._command_lock:
            self._cancel_requests[job_id] = reason

    def _poll_command_if_needed(self, now: float) -> None:
        """后台线程轮询服务命令队列（WS 未连接时回退，避免 HTTP 阻塞仿真主循环）。"""
        if self._service_socket is not None and self._service_socket.connected():
            return
        if self._command_thread is not None and self._command_thread.is_alive():
            return
        if now < self._next_command_poll_at:
            return
        self._next_command_poll_at = now + COMMAND_POLL_INTERVAL_S
        session_id = self._session_id

        def worker() -> None:
            try:
                query = urllib.parse.urlencode({"session_id": session_id})
                with self._opener.open(
                    f"{self._catalog_url}/runtime/command?{query}",
                    timeout=COMMAND_POLL_TIMEOUT_S,
                ) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                if not isinstance(payload, dict):
                    return
                if self._service_socket is not None and self._service_socket.connected():
                    return
                command = payload.get("command")
                if not isinstance(command, dict):
                    return
                job_id = str(payload.get("job_id") or "")
                entry = {
                    "job_id": job_id,
                    "command": command,
                    "timeout_s": payload.get("timeout_s"),
                }
                with self._command_lock:
                    if job_id and (
                        (self._active_job is not None and self._active_job.get("job_id") == job_id)
                        or any(item.get("job_id") == job_id for item in self._pending_commands)
                    ):
                        return
                    self._pending_commands.append(entry)
            except Exception:  # noqa: BLE001 - 服务不可达/超时静默重试
                pass

        self._command_thread = threading.Thread(
            target=worker, name="session-command-poll", daemon=True
        )
        self._command_thread.start()

    def _report_job(self, job_id: str, event: str, **fields: Any) -> None:
        """向服务回报作业事件；优先 WS，必要时回退 HTTP。job_id 为空时静默跳过。"""
        if not job_id:
            return
        payload: dict[str, Any] = {"job_id": job_id}
        for key in ("progress", "message", "result", "error"):
            value = fields.get(key)
            if value is not None:
                payload[key] = value
        socket_client = self._service_socket
        if socket_client is not None and socket_client.connected():
            if socket_client.report_job(event, payload):
                return
        body: dict[str, Any] = {"event": event}
        if fields.get("progress") is not None:
            body["progress"] = fields["progress"]
        if fields.get("message"):
            body["message"] = str(fields["message"])
        if isinstance(fields.get("result"), dict):
            body["result"] = fields["result"]
        if isinstance(fields.get("error"), dict):
            body["error"] = fields["error"]
        try:
            request = urllib.request.Request(
                f"{self._catalog_url}/commands/jobs/{urllib.parse.quote(job_id)}/report",
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self._opener.open(request, timeout=JOB_REPORT_TIMEOUT_S) as response:
                response.read()
        except Exception as exc:  # noqa: BLE001 - 回报失败静默重试，不影响仿真
            LOGGER.debug("命令作业 %s 回报 %s 失败：%s", job_id, event, exc)

    def _cancel_active_job(self, reason: str) -> bool:
        """取消当前活动作业：清空动画并回报 canceled。"""
        with self._command_lock:
            active = self._active_job
            self._active_job = None
        if active is None:
            return False
        self._clear_motions()
        self._report_job(
            str(active.get("job_id") or ""),
            "canceled",
            message=f"已取消（{reason}）",
        )
        return True

    def _apply_cancel_requests(self) -> None:
        """处理 WS 下发的取消/超时请求：打断活动作业或移除尚未开始的队列项。"""
        with self._command_lock:
            if not self._cancel_requests:
                return
            requests = dict(self._cancel_requests)
            self._cancel_requests.clear()
        for job_id, reason in requests.items():
            with self._command_lock:
                active = self._active_job
                active_match = active is not None and str(active.get("job_id") or "") == job_id
            if active_match:
                self._cancel_active_job(reason)
                continue
            removed = False
            with self._command_lock:
                for index, entry in enumerate(self._pending_commands):
                    if str(entry.get("job_id") or "") == job_id:
                        del self._pending_commands[index]
                        removed = True
                        break
            # 队列中未开始的命令也要回执；未知/已终态 job 服务端会忽略。
            if removed or job_id:
                self._report_job(job_id, "canceled", message=f"已取消（{reason}）")

    def _consume_pending_command(self) -> None:
        """消费本地待执行队列：控制类可并行/打断，普通命令占用独占执行槽。"""
        while True:
            with self._command_lock:
                if not self._pending_commands:
                    return
                head = self._pending_commands[0]
                command = head.get("command") if isinstance(head.get("command"), dict) else {}
                kind = str(command.get("kind") or "")
                is_control = kind in CONTROL_KINDS
                if self._active_job is not None and not is_control:
                    return
                if not is_control and self._is_busy():
                    return
                self._pending_commands.popleft()
            if is_control and kind in INTERRUPT_KINDS:
                self._cancel_active_job(f"interrupted_by_{kind.replace('.', '_')}")
            self._start_job_entry(head, is_control=is_control)
            if is_control:
                continue
            return

    def _start_job_entry(self, entry: dict[str, Any], *, is_control: bool) -> None:
        job_id = str(entry.get("job_id") or "")
        raw_command = entry.get("command")
        command: dict[str, Any] = raw_command if isinstance(raw_command, dict) else {}
        kind = str(command.get("kind") or "")
        self._report_job(job_id, "accepted", message="Kit 已接收")
        self._report_job(job_id, "started", message="执行中")
        active: dict[str, Any] | None = None
        if not is_control:
            active = {
                "job_id": job_id,
                "command": command,
                "kind": kind,
                "result": None,
                "result_extra": {},
                "last_progress": None,
                "last_progress_at": 0.0,
            }
            with self._command_lock:
                self._active_job = active
        try:
            result = self._execute_command(command, active)
        except CommandError as exc:
            LOGGER.warning(
                "会话 %s 控制命令 %s 失败（%s）：%s",
                self._session_id,
                kind,
                exc.code,
                exc.message,
            )
            if not is_control:
                with self._command_lock:
                    if self._active_job is active:
                        self._active_job = None
                self._clear_motions()
            self._report_job(
                job_id,
                "failed",
                error={"code": exc.code, "message": exc.message},
                message=exc.message,
            )
            return
        except Exception as exc:  # noqa: BLE001 - 单条命令失败不影响仿真
            LOGGER.exception(
                "会话 %s 执行控制命令 %s 异常：%s", self._session_id, kind, command
            )
            message = str(exc) or "Kit 执行异常"
            if not is_control:
                with self._command_lock:
                    if self._active_job is active:
                        self._active_job = None
                self._clear_motions()
            self._report_job(
                job_id,
                "failed",
                error={"code": "kit_error", "message": message},
                message=message,
            )
            return
        if is_control:
            self._report_job(
                job_id,
                "completed",
                result=result if isinstance(result, dict) else {},
                message=f"{kind} 完成",
            )
            return
        assert active is not None
        if isinstance(result, dict) and not self._is_busy():
            with self._command_lock:
                if self._active_job is active:
                    self._active_job = None
            self._report_job(job_id, "completed", result=result, message=f"{kind} 完成")
            return
        if isinstance(result, dict):
            active["result"] = result

    def _job_progress(self) -> float | None:
        """按仿真时间估算当前动画作业完成度（0..1）；无可估算动画时返回 None。"""
        now = self._sim_time
        fractions: list[float] = []
        if self._arm_motion is not None:
            motion = self._arm_motion
            duration = max(1e-3, float(motion.get("duration") or 0.0))
            fractions.append(
                min(1.0, max(0.0, (now - float(motion.get("start") or 0.0)) / duration))
            )
        if self._gripper_motion is not None:
            motion = self._gripper_motion
            duration = max(1e-3, float(motion.get("duration") or 0.0))
            fractions.append(
                min(1.0, max(0.0, (now - float(motion.get("start") or 0.0)) / duration))
            )
        for motion in self._motions:
            duration = max(1e-3, float(motion.get("duration") or 0.0))
            fractions.append(
                min(1.0, max(0.0, (now - float(motion.get("start") or 0.0)) / duration))
            )
        if not fractions:
            return None
        return max(0.0, min(0.999, max(fractions)))

    def _advance_active_job(self) -> None:
        """推进活动作业：动画期间节流回报 progress，空闲时回报 completed。"""
        with self._command_lock:
            active = self._active_job
        if active is None:
            return
        if self._is_busy():
            if self._paused:
                return
            now = time.monotonic()
            last_at = float(active.get("last_progress_at") or 0.0)
            if now - last_at < JOB_PROGRESS_INTERVAL_S:
                return
            progress = self._job_progress()
            if progress is None:
                return
            last_value = active.get("last_progress")
            if (
                isinstance(last_value, (int, float))
                and progress - float(last_value) < JOB_PROGRESS_MIN_DELTA
                and progress < 0.999
            ):
                return
            active["last_progress_at"] = now
            active["last_progress"] = progress
            self._report_job(
                str(active.get("job_id") or ""),
                "progress",
                progress=round(progress, 3),
                message=f"{active.get('kind')} 执行中",
            )
            return
        result = active.get("result")
        if not isinstance(result, dict):
            result = self._build_job_result(active)
        with self._command_lock:
            if self._active_job is active:
                self._active_job = None
        self._report_job(
            str(active.get("job_id") or ""),
            "completed",
            result=result,
            message=f"{active.get('kind')} 完成",
        )

    def _build_job_result(self, active: dict[str, Any]) -> dict[str, Any]:
        command = active.get("command") if isinstance(active.get("command"), dict) else {}
        kind = str(active.get("kind") or command.get("kind") or "")
        target = str(command.get("target") or "")
        extra = (
            active.get("result_extra") if isinstance(active.get("result_extra"), dict) else {}
        )
        params = command.get("params") if isinstance(command.get("params"), dict) else {}
        prim_path = str(
            extra.get("prim_path") or (self._resolve_command_prim(command) if target else "")
        )
        joints = (
            [float(v) for v in self._arm_q.tolist()] if self._arm_q is not None else []
        )
        if kind == "arm.move_pose":
            tool = self._tool_world_pose_dict()
            requested = [
                float(v) for v in _vector(command.get("position"), 3, (0.0, 0.0, 0.0))
            ]
            orientation = [
                float(v)
                for v in _vector(command.get("orientation"), 4, (1.0, 0.0, 0.0, 0.0))
            ]
            final_pose = tool or {"position": requested, "orientation": orientation}
            return {
                "target": target,
                "final_pose": final_pose,
                **final_pose,
                "joints": joints,
            }
        if kind == "arm.move_joints":
            return {
                "target": target,
                "joints": joints or [float(v) for v in extra.get("joints") or []],
                "duration": extra.get("duration"),
            }
        if kind == "arm.home":
            tool = self._tool_world_pose_dict()
            final_pose = tool or {
                "position": [
                    float(v)
                    for v in _vector(extra.get("target_position"), 3, (0.0, 0.0, 0.0))
                ],
                "orientation": [1.0, 0.0, 0.0, 0.0],
            }
            return {
                "target": target,
                "pose": extra.get("pose")
                or str(command.get("pose") or params.get("pose") or "home"),
                "final_pose": final_pose,
                **final_pose,
                "joints": joints,
            }
        if kind in {"arm.move_by", "arm.approach_object"}:
            tool = self._tool_world_pose_dict()
            final_pose = tool or {
                "position": [
                    float(v)
                    for v in (extra.get("requested_position") or [0.0, 0.0, 0.0])
                ],
                "orientation": [1.0, 0.0, 0.0, 0.0],
            }
            return {
                "target": target,
                "final_pose": final_pose,
                **final_pose,
                "joints": joints,
                "delta": extra.get("delta"),
                "requested_position": extra.get("requested_position"),
            }
        if kind == "object.move_by":
            position = self._prim_position(prim_path) if prim_path else None
            if position is None:
                position = extra.get("requested_position") or [0.0, 0.0, 0.0]
            final_pose = {
                "position": [float(v) for v in position],
                "orientation": self._prim_orientation(prim_path)
                if prim_path
                else [1.0, 0.0, 0.0, 0.0],
            }
            grasped = self._grasped_id()
            return {
                "target": target,
                "final_pose": final_pose,
                **final_pose,
                "delta": extra.get("delta"),
                "carried": bool(extra.get("carried")) or bool(
                    grasped and grasped in {target, prim_path}
                ),
            }
        if kind == "arm.set_gripper":
            return {
                "target": target,
                "value": float(self._gripper_value),
                "grasped": self._grasped_id(),
            }
        if kind == "object.move":
            position = self._prim_position(prim_path) if prim_path else None
            if position is None:
                position = extra.get("requested_position") or [0.0, 0.0, 0.0]
            final_pose = {
                "position": [float(v) for v in position],
                "orientation": self._prim_orientation(prim_path)
                if prim_path
                else (extra.get("orientation") or [1.0, 0.0, 0.0, 0.0]),
            }
            grasped = self._grasped_id()
            carried = bool(extra.get("carried")) or bool(
                grasped and grasped in {target, prim_path}
            )
            return {
                "target": target,
                "final_pose": final_pose,
                **final_pose,
                "carried": carried,
            }
        if kind == "object.drop":
            position = self._prim_position(prim_path) if prim_path else None
            if position is None:
                position = extra.get("requested_position") or [0.0, 0.0, 0.0]
            rest_pose = {
                "position": [float(v) for v in position],
                "orientation": self._prim_orientation(prim_path)
                if prim_path
                else (extra.get("orientation") or [1.0, 0.0, 0.0, 0.0]),
            }
            return {
                "target": target,
                "rest_pose": rest_pose,
                **rest_pose,
                "released": bool(extra.get("released", True)),
            }
        if kind == "arm.stop":
            return {
                "stopped_at": {"joints": joints, "gripper": float(self._gripper_value)}
            }
        return {"target": target, "kind": kind}
