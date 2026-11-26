from __future__ import annotations

from typing import Any


class BlindrosterError(Exception):
    """Base class for expected, JSON-reportable errors."""

    code = "blindroster_error"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_json(self) -> dict[str, Any]:
        return {"ok": False, "error": self.code, "message": self.message, **self.details}


class CaseValidationError(BlindrosterError):
    code = "invalid_case"


class RequestValidationError(BlindrosterError):
    code = "invalid_request"


class RevisionConflict(BlindrosterError):
    code = "revision_conflict"

    def __init__(self, expected_revision: int, current_revision: int):
        super().__init__(
            f"expected revision {expected_revision}, but database is at {current_revision}",
            details={
                "expected_revision": expected_revision,
                "current_revision": current_revision,
            },
        )
        self.expected_revision = expected_revision
        self.current_revision = current_revision


class RequestIdConflict(BlindrosterError):
    code = "request_id_conflict"


class UnsafeRelease(BlindrosterError):
    code = "release_fails_anonymity"

    def __init__(self, report: dict[str, Any]):
        super().__init__("one or more alliances/joint queries do not meet their thresholds")
        self.report = report
        self.details = {"report": report}
