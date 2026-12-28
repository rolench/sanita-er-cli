"""Two-step changes: a command prepares a plan and sends nothing, ``confirm`` carries it out.

The plan holds the exact request and the person it is for. It is stored ``0600``, expires after ten
minutes and is deleted *before* the request leaves, so the same plan can never be sent twice.
"""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from sanita_er_cli.config import write_private
from sanita_er_cli.errors import PolicyError, ValidationError

TTL_SECONDS = 600
_CODE_RE = re.compile(r"^[0-9a-f]{8}$")


@dataclass(frozen=True)
class Plan:
    code: str
    operation: str
    person: str
    summary: dict[str, Any]
    expires: float
    path: dict[str, str]
    params: dict[str, Any]
    body: Any
    headers: dict[str, str]


class PlanStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _file(self, code: str) -> Path:
        if not _CODE_RE.match(code):
            raise ValidationError(f"Invalid confirmation code {code!r}")
        return self.directory / f"{code}.json"

    def create(
        self,
        operation: str,
        person: str,
        summary: dict[str, Any],
        now: float,
        *,
        path: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Plan:
        self.purge(now)
        plan = Plan(
            code=secrets.token_hex(4),
            operation=operation,
            person=person,
            summary=summary,
            expires=now + TTL_SECONDS,
            path=path or {},
            params=params or {},
            body=body,
            headers=headers or {},
        )
        write_private(self._file(plan.code), json.dumps(asdict(plan), ensure_ascii=False))
        return plan

    def take(self, code: str, now: float) -> Plan:
        """Read a plan and delete it."""
        file = self._file(code)
        try:
            plan = Plan(**json.loads(file.read_text(encoding="utf-8")))
            file.unlink()
        except FileNotFoundError as exc:
            raise PolicyError(
                "There is no plan with this code (already used, or expired)",
                hint="Prepare the operation again to see what it would do.",
                reason="unknownPlan",
            ) from exc
        if plan.expires < now:
            raise PolicyError(
                "This plan has expired",
                hint="Prepare the operation again: slots may have changed.",
                reason="expiredPlan",
            )
        return plan

    def purge(self, now: float) -> None:
        for file in self.directory.glob("*.json"):
            try:
                expired = json.loads(file.read_text(encoding="utf-8"))["expires"] < now
            except (OSError, ValueError, KeyError, TypeError):
                expired = True
            if expired:
                file.unlink(missing_ok=True)
