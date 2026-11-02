"""Error types and stable exit codes.

Every failure surfaces as a :class:`SaniError` so the CLI can print one machine-readable
JSON error object and exit with a documented code.
"""

from __future__ import annotations

from enum import IntEnum
from typing import Any


class ExitCode(IntEnum):
    """Process exit codes. These are part of the public interface."""

    OK = 0
    UPSTREAM = 1
    SETUP = 2
    VALIDATION = 3
    POLICY = 4
    INTERNAL = 5
    NO_MATCH = 6


class SaniError(Exception):
    """Base class for all expected errors."""

    exit_code: ExitCode = ExitCode.INTERNAL
    reason: str = "internal"

    def __init__(
        self,
        message: str,
        *,
        hint: str | None = None,
        reason: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        if reason is not None:
            self.reason = reason
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        error: dict[str, Any] = {
            "exitCode": int(self.exit_code),
            "reason": self.reason,
            "message": self.message,
        }
        if self.hint:
            error["hint"] = self.hint
        error.update(self.details)
        return {"error": error}


class ValidationError(SaniError):
    """Invalid user input (bad NRE, province, date, interval...)."""

    exit_code = ExitCode.VALIDATION
    reason = "invalidArgument"


class SetupError(SaniError):
    """Something local is missing: a login, the optional browser dependency, Chrome."""

    exit_code = ExitCode.SETUP
    reason = "setupRequired"


class LoginRequired(SetupError):
    """There is no valid CUPWeb session: the user has to sign in again."""

    reason = "loginRequired"

    def __init__(self, message: str = "You are not signed in to CUPWeb", **kwargs: Any) -> None:
        kwargs.setdefault("hint", "Run `sanita-er auth login` and sign in with SPID or CIE.")
        super().__init__(message, **kwargs)


class PolicyError(SaniError):
    """A built-in safety rule refused the action (for example a polling interval too short)."""

    exit_code = ExitCode.POLICY
    reason = "policyDenied"


class NetworkError(SaniError):
    """The service could not be reached."""

    exit_code = ExitCode.UPSTREAM
    reason = "networkError"


class UpstreamError(SaniError):
    """CUPWeb answered with an error or with a page the CLI does not understand."""

    exit_code = ExitCode.UPSTREAM
    reason = "upstreamError"

    def __init__(
        self,
        message: str,
        *,
        service: str = "cupweb",
        http_status: int | None = None,
        hint: str | None = None,
        reason: str | None = None,
    ) -> None:
        details: dict[str, Any] = {"service": service}
        if http_status is not None:
            details["httpStatus"] = http_status
        super().__init__(message, hint=hint, reason=reason, details=details)
        self.service = service
        self.http_status = http_status


class NoMatch(SaniError):
    """``watch`` ended without finding a slot that satisfies the filters."""

    exit_code = ExitCode.NO_MATCH
    reason = "noMatch"
