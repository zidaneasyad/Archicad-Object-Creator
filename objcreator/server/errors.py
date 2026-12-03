"""One error shape for HTTP responses and failed jobs (docs/V2_API.md section 11)."""
from __future__ import annotations


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = "", detail: dict | None = None, retryable: bool = False):
        super().__init__(message or code)
        self.status, self.code, self.message = status, code, message or code
        self.detail, self.retryable = detail or {}, retryable

    def body(self) -> dict:
        return {"error": err(self.code, self.message, self.detail, self.retryable)}


def err(code: str, message: str = "", detail: dict | None = None, retryable: bool = False) -> dict:
    return {"code": code, "message": message, "detail": detail or {}, "retryable": retryable}


def not_found(what: str = "resource") -> ApiError:
    return ApiError(404, "not_found", f"unknown {what}")
