"""Domain exceptions raised by the shared service layer.

Keeping errors framework-agnostic lets:
- FastAPI REST routes map them to proper HTTP codes (400 / 403 / 404 / 409).
- Phase 3 MCP tools return clean structured error messages without crashing the session.
"""

from __future__ import annotations


class ServiceError(Exception):
    http_status: int = 400
    code: str = "SERVICE_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class ValidationError(ServiceError):
    http_status = 400
    code = "VALIDATION_ERROR"


class NotFoundError(ServiceError):
    http_status = 404
    code = "NOT_FOUND"


class ConflictError(ServiceError):
    http_status = 409
    code = "CONFLICT"


class GuardrailError(ServiceError):
    http_status = 403
    code = "GUARDRAIL_BLOCKED"
