# -*- coding: utf-8 -*-
"""命令执行上下文：一条命令在执行瞬间的归一化视图。

``CommandContext`` 为冻结 dataclass，承载原始 ``command``、作业句柄 ``job``、解析
后的 ``kind`` / ``target`` / ``params`` / ``prim_path``、带默认值的
``position`` / ``orientation``、``duration`` / ``height`` / ``grip_value`` 以及仿真
时钟 ``now``。 :meth:`CommandContext.build` 统一完成公共解析（默认值、向量定长
归一、夹爪值夹取到 [0,1]、target 到 prim 路径的解析）；各命令 Mixin 方法签名统一
为 ``_cmd_<域>_<动作>(self, ctx)``，只从 ``ctx`` 取所需字段。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .parsing import vector_values


@dataclass(frozen=True)
class CommandContext:
    """一条命令在执行瞬间的归一化视图（解析结果 + 作业句柄 + 仿真时钟）。

    上下文不可变；需要在处理器间转发并改写个别字段时（如
    ``object.move_by`` 委托给 ``object.move``），用
    ``dataclasses.replace(ctx, ...)`` 派生新上下文。
    """

    command: dict[str, Any]
    job: dict[str, Any] | None
    kind: str
    target: str
    params: dict[str, Any]
    prim_path: str
    position: list[float]
    orientation: list[float]
    duration: float
    height: float
    grip_value: float
    now: float

    @classmethod
    def build(cls, stage: Any, command: dict[str, Any], job: dict[str, Any] | None) -> "CommandContext":
        """从舞台控制器与原始 command 构造上下文；解析逻辑与旧方法逐行一致。"""
        target = str(command.get("target") or "")
        params = command.get("params") if isinstance(command.get("params"), dict) else {}
        return cls(
            command=command,
            job=job,
            kind=str(command.get("kind") or ""),
            target=target,
            params=params,
            prim_path=stage._resolve_command_prim(command) if target else "",
            position=vector_values(command.get("position"), 3, (0.0, 0.0, 0.0)),
            orientation=vector_values(command.get("orientation"), 4, (1.0, 0.0, 0.0, 0.0)),
            duration=stage._number(command.get("duration"), 0.0, minimum=0.0),
            height=stage._number(command.get("height"), 0.3, minimum=0.0),
            grip_value=min(1.0, max(0.0, stage._number(command.get("value", 1.0), 1.0))),
            now=stage._sim_time,
        )
