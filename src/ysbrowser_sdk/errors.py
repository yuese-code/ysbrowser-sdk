"""Errors deliberately omit upstream messages, which can contain credentials."""
from __future__ import annotations

from typing import Any


class SDKError(RuntimeError):
    def __init__(self, code: str, stage: str, message: str, *, context_id: str | None = None,
                 details: dict[str, Any] | None = None, original_error: Exception | None = None):
        self.code = code
        self.stage = stage
        self.context_id = context_id
        self.details = details or {}
        self.original_error = original_error
        self.message = message
        super().__init__(f"[{code}] {stage}: {message}")

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "stage": self.stage, "message": self.message,
                "context_id": self.context_id, "details": self.details}


class ConfigurationError(SDKError):
    def __init__(self, message: str):
        super().__init__("INVALID_CONFIG", "validate", message)


class CompatibilityError(SDKError):
    pass


class FingerprintLockedError(SDKError):
    pass


class ProxyCheckError(SDKError):
    pass
