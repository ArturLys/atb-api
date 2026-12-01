"""Custom exceptions for atb-api."""

from __future__ import annotations

from typing import Any


class AtbError(Exception):
    """Base exception for ATB Market API errors."""


class AuthRequiredError(AtbError):
    """Raised when an operation requires an authenticated user session."""


class ApiResponseError(AtbError):
    """Raised when ATB HTTP endpoints return an error status or unexpected payload."""

    def __init__(self, status_code: int, message: str, payload: Any = None) -> None:
        self.status_code = status_code
        self.payload = payload
        super().__init__(f"HTTP {status_code}: {message}")
