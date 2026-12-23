"""Validation of every value that ends up in a request, a path or a filter."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta
from urllib.parse import urlparse

from sanita_er_cli.errors import ValidationError

MIN_INTERVAL_SECONDS = 300

_NRE_RE = re.compile(r"^[0-9A-Z]{15}$")
_PROVINCE_RE = re.compile(r"^[A-Z]{2}$")
_DURATION_RE = re.compile(r"^(?:(?P<d>\d+)d)?(?:(?P<h>\d+)h)?(?:(?P<m>\d+)m)?(?:(?P<s>\d+)s)?$")
_RELATIVE_RE = re.compile(r"^([+-])(\d{1,4})d$")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def normalize(text: str) -> str:
    """Lowercase, accent-free, single-spaced text for tolerant comparisons."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", stripped.lower()).split())


def nre(value: str) -> str:
    """The 15-character electronic prescription number (NRE), upper-cased."""
    cleaned = "".join(value.split()).upper()
    if not _NRE_RE.match(cleaned):
        raise ValidationError(
            f"{value!r} is not a valid NRE",
            hint="The NRE is the 15-character code on the prescription, e.g. 080A0XXXXXXXXXX.",
            reason="invalidNre",
        )
    return cleaned


def province(value: str) -> str:
    cleaned = value.strip().upper()
    if not _PROVINCE_RE.match(cleaned):
        raise ValidationError(
            f"{value!r} is not a province code",
            hint="Use the two letters of the province, e.g. MO.",
        )
    return cleaned


def provinces(values: list[str] | tuple[str, ...]) -> list[str]:
    return [province(v) for v in values]


def free_text(value: str, *, what: str, max_length: int = 80) -> str:
    cleaned = " ".join(value.split())
    if not cleaned or len(cleaned) > max_length or re.search(r"[\x00-\x1f\x7f]", value):
        raise ValidationError(f"Invalid {what}: {value!r}")
    return cleaned


def parse_date(text: str, today: date) -> date:
    """``today``, ``tomorrow``, ``+14d``, ``-7d``, ``YYYY-MM-DD`` or ``DD/MM/YYYY``."""
    raw = text.strip().lower()
    if raw == "today":
        return today
    if raw == "tomorrow":
        return today + timedelta(days=1)
    rel = _RELATIVE_RE.match(raw)
    if rel:
        days = int(rel.group(2))
        return today + timedelta(days=days if rel.group(1) == "+" else -days)
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise ValidationError(
        f"Unrecognised date {text!r}", hint="Use today, +14d, YYYY-MM-DD or DD/MM/YYYY."
    )


def parse_duration(text: str) -> int:
    """``90s``, ``10m``, ``2h``, ``1h30m``, ``2d`` as a number of seconds."""
    raw = text.strip().lower()
    match = _DURATION_RE.match(raw)
    if not raw or not match or not any(match.groupdict().values()):
        raise ValidationError(
            f"Unrecognised duration {text!r}",
            hint="Use a number and a unit: 90s, 10m, 2h, 1h30m, 2d.",
        )
    parts = {k: int(v) for k, v in match.groupdict().items() if v}
    return (
        parts.get("d", 0) * 86400
        + parts.get("h", 0) * 3600
        + parts.get("m", 0) * 60
        + parts.get("s", 0)
    )


def phone(value: str) -> str:
    cleaned = re.sub(r"[\s./-]", "", value)
    if not re.fullmatch(r"\+?\d{6,15}", cleaned):
        raise ValidationError(f"{value!r} is not a phone number")
    return cleaned


def email(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) > 120 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s.]+", cleaned):
        raise ValidationError(f"{value!r} is not an e-mail address")
    return cleaned


def identifier(value: str, *, what: str) -> str:
    """An identifier that ends up in a URL path or query."""
    cleaned = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,120}", cleaned) or set(cleaned) <= {"."}:
        raise ValidationError(f"Invalid {what} {value!r}")
    return cleaned


def loopback_url(url: str) -> str:
    """Only a browser on this very computer may be asked for cookies."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https", "ws", "wss"} or parsed.hostname not in LOOPBACK_HOSTS:
        raise ValidationError(
            f"{url!r} is not a local address",
            hint="The browser debugging endpoint must be on 127.0.0.1 or localhost.",
            reason="notLoopback",
        )
    return url.rstrip("/")
