"""Shared domain exception for service-to-router error translation."""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    """Expected business or validation failure raised by service functions."""

    def __init__(self, detail: Any, status_code: int = 400) -> None:
        super().__init__(str(detail))
        self.detail = detail
        self.status_code = status_code
