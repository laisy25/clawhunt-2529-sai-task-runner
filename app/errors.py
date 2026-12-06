"""错误码与业务异常。"""

from __future__ import annotations


class ErrorCode:
    TIMEOUT = "TIMEOUT"
    MAX_ATTEMPTS_EXCEEDED = "MAX_ATTEMPTS_EXCEEDED"
    UNSUPPORTED_TASK_TYPE = "UNSUPPORTED_TASK_TYPE"
    HANDLER_ERROR = "HANDLER_ERROR"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    TASK_CANCELLED = "TASK_CANCELLED"
    INVALID_STATE = "INVALID_STATE"
    INVALID_INPUT = "INVALID_INPUT"
    NOT_FOUND = "NOT_FOUND"


class SAIError(Exception):
    """带平台错误码的业务异常。"""

    status_code = 400

    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        if status_code is not None:
            self.status_code = status_code


class NotFound(SAIError):
    status_code = 404

    def __init__(self, message: str = "task not found") -> None:
        super().__init__(ErrorCode.NOT_FOUND, message, 404)


class InvalidState(SAIError):
    status_code = 409

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message, 409)
