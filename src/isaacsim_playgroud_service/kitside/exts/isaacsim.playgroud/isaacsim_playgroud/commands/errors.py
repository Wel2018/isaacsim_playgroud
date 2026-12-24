# -*- coding: utf-8 -*-
"""命令执行层的统一业务异常类型，所有可预期的命令失败都抛出 :class:`CommandError`。"""

from __future__ import annotations


class CommandError(Exception):
    """命令执行失败；code 会作为作业 error.code 回报服务端。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
