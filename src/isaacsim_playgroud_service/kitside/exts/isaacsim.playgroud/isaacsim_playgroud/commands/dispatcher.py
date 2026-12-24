# -*- coding: utf-8 -*-
"""命令分发 Mixin：``_execute_command`` 收敛为「构造上下文 → 查注册表 → 调对应 Mixin 方法」。

新增命令的扩展方式：

1. 在本包对应域目录（或新域目录）新增一个 ``<动作>.py``，实现一个 Mixin 类与
   ``_cmd_<域>_<动作>(self, ctx)`` 方法；
2. 在域 ``__init__.py`` 的域 Mixin 基类列表中加入该 Mixin；
3. 在 :data:`isaacsim_playgroud.commands.registry.COMMAND_HANDLERS` 注册
   ``"<域>.<动作>": "_cmd_<域>_<动作>"``。

``SessionStageController`` 继承 :class:`~isaacsim_playgroud.commands.AllCommandsMixin`
后即获得本方法，调用点（作业生命周期框架）无需任何改动。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from .context import CommandContext
from .host import StageHost
from .errors import CommandError
from .registry import COMMAND_HANDLERS

# 注册表中的处理器统一签名：接收 CommandContext，返回结果字典或 None。
CommandHandler = Callable[[CommandContext], dict[str, Any] | None]


class CommandDispatcherMixin(StageHost):
    """提供薄分发器 ``_execute_command``；具体命令实现由同级各命令 Mixin 组合提供。"""

    def _execute_command(
        self, command: dict[str, Any], job: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """按 ``command['kind']`` 分发到注册表中的 Mixin 处理器。"""
        ctx = CommandContext.build(self, command, job)
        handler_name = COMMAND_HANDLERS.get(ctx.kind)
        if handler_name is None:
            raise CommandError("unknown_command_kind", f"未知控制命令类型：{ctx.kind}")
        handler = cast(CommandHandler | None, getattr(self, handler_name, None))
        if not callable(handler):
            raise CommandError(
                "handler_not_assembled",
                f"命令 {ctx.kind} 已注册但处理器未组合进 SessionStageController：{handler_name}",
            )
        return handler(ctx)
