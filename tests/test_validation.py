"""Every value that reaches a request, a path or a filter is validated."""

from __future__ import annotations

from datetime import date

import pytest

from sanita_er_cli import validation
from sanita_er_cli.errors import ValidationError

TODAY = date(2026, 11, 2)


def test_nre() -> None:
    assert validation.nre(" 080a 0000 0000 001 ") == "080A00000000001"
    for bad in ("", "123", "080A0000000000!", "080A000000000012", "080A0000000000"):
        with pytest.raises(ValidationError) as err:
            validation.nre(bad)
        assert err.value.reason == "invalidNre"


def test_province() -> None:
    assert validation.provinces(["mo", " re "]) == ["MO", "RE"]
    for bad in ("RIM", "R", "1N", ""):
        with pytest.raises(ValidationError):
            validation.province(bad)


def test_free_text() -> None:
    assert validation.free_text("  Castelfranco   di Esempio ", what="municipality") == (
        "Castelfranco di Esempio"
    )
    for bad in ("", "x" * 200, "a\x00b", "a\nb"):
        with pytest.raises(ValidationError):
            validation.free_text(bad, what="facility")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("today", date(2026, 11, 2)),
        ("tomorrow", date(2026, 11, 3)),
        ("+14d", date(2026, 11, 16)),
        ("-7d", date(2026, 10, 26)),
        ("2026-12-25", date(2026, 12, 25)),
        ("25/12/2026", date(2026, 12, 25)),
    ],
)
def test_parse_date(text: str, expected: date) -> None:
    assert validation.parse_date(text, TODAY) == expected


def test_parse_date_rejects_nonsense() -> None:
    for bad in ("soon", "2026-13-01", "31/02/2026", "+d"):
        with pytest.raises(ValidationError):
            validation.parse_date(bad, TODAY)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("90s", 90), ("10m", 600), ("2h", 7200), ("1h30m", 5400), ("2d", 172800), ("1d1h1m1s", 90061)],
)
def test_parse_duration(text: str, seconds: int) -> None:
    assert validation.parse_duration(text) == seconds


def test_parse_duration_needs_a_unit() -> None:
    for bad in ("", "10", "m", "1x", "-5m", "h1"):
        with pytest.raises(ValidationError):
            validation.parse_duration(bad)


def test_contacts_and_identifiers() -> None:
    assert validation.phone("+39 333 000-0000") == "+393330000000"
    assert validation.email(" a@example.it ") == "a@example.it"
    assert validation.identifier("S1.2.3", what="id") == "S1.2.3"
    for bad in ("12", "call me", "+39 333 x"):
        with pytest.raises(ValidationError):
            validation.phone(bad)
    for bad in ("a@b", "a b@example.it", ""):
        with pytest.raises(ValidationError):
            validation.email(bad)
    for bad in ("..", "a/b", "a?b", ""):
        with pytest.raises(ValidationError):
            validation.identifier(bad, what="id")


def test_loopback_url() -> None:
    assert validation.loopback_url("http://127.0.0.1:9222/") == "http://127.0.0.1:9222"
    assert validation.loopback_url("http://localhost:9222") == "http://localhost:9222"
    assert validation.loopback_url("ws://[::1]:9222/devtools/browser/x").startswith("ws://")
    for bad in (
        "http://192.168.1.5:9222",
        "http://evil.example/",
        "file:///etc/passwd",
        "ftp://127.0.0.1",
    ):
        with pytest.raises(ValidationError) as err:
            validation.loopback_url(bad)
        assert err.value.reason == "notLoopback"


def test_normalize() -> None:
    assert validation.normalize("  Forlì-Prova, S. Esempio!") == "forli prova s esempio"
