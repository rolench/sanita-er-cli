"""The saved CUPWeb session: cookies on disk (mode 0600) and which profile is active.

The cookies are credentials. They are written with owner-only permissions, never printed (not
even with ``--debug``) and only sent to cupweb.it. ``describe()`` is the only view that leaves
this module and it contains names and dates, never values.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from sanita_er_cli.config import write_private
from sanita_er_cli.errors import LoginRequired, ValidationError

SELF = "self"
UNKNOWN = "unknown"
SESSION_COOKIE = "JSESSIONID"


@dataclass
class SessionData:
    cookies: list[dict[str, Any]]
    saved_at: str
    validated_at: str | None = None
    # Who the server-side session currently acts for: "self", a delegation index, or "unknown".
    profile: str = SELF
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def has_session_cookie(self) -> bool:
        return any(c.get("name") == SESSION_COOKIE for c in self.cookies)


class SessionStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> SessionData | None:
        if not self.path.is_file():
            return None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            cookies = [dict(c) for c in raw["cookies"]]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValidationError(
                f"Cannot read the saved session: {exc}",
                hint="Run `sanita-er auth logout` and sign in again.",
            ) from exc
        return SessionData(
            cookies=cookies,
            saved_at=str(raw.get("savedAt", "")),
            validated_at=raw.get("validatedAt"),
            profile=str(raw.get("profile", SELF)),
        )

    def require(self) -> SessionData:
        data = self.load()
        if data is None or not data.has_session_cookie:
            raise LoginRequired()
        return data

    def save(self, data: SessionData) -> None:
        payload = {
            "version": 1,
            "savedAt": data.saved_at,
            "validatedAt": data.validated_at,
            "profile": data.profile,
            "cookies": data.cookies,
        }
        write_private(self.path, json.dumps(payload, indent=2))

    def new(self, cookies: list[dict[str, Any]], now: datetime, profile: str = SELF) -> SessionData:
        data = SessionData(
            cookies=cookies,
            saved_at=now.isoformat(timespec="seconds"),
            validated_at=now.isoformat(timespec="seconds"),
            profile=profile,
        )
        self.save(data)
        return data

    def delete(self) -> bool:
        if self.path.exists():
            self.path.unlink()
            return True
        return False


def describe(data: SessionData | None) -> dict[str, Any]:
    """Facts about the saved session that are safe to print: no cookie values."""
    if data is None:
        return {"saved": False}
    return {
        "saved": True,
        "savedAt": data.saved_at,
        "validatedAt": data.validated_at,
        "profile": data.profile,
        "cookies": sorted(str(c.get("name")) for c in data.cookies),
    }
