"""Shared fixtures. Unit tests never touch the network: HTTP is mocked with ``responses``."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import responses

from sanita_er_cli import cli
from sanita_er_cli import config as cfg
from sanita_er_cli.http import Http
from sanita_er_cli.session import SessionStore

FIXTURES = Path(__file__).parent / "fixtures"
ROME = ZoneInfo("Europe/Rome")
START = datetime(2026, 11, 2, 10, 0, tzinfo=ROME)
BASE = "https://www.cupweb.it/cup_web_regionale"
WIZARD = f"{BASE}/prenotazioneSpecialistica.htm"
NRE = "080A00000000001"
SECRET_COOKIE = "FAKESESSIONVALUE0123456789ABCDEF.apicup1"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class Clock:
    """A clock that only moves when something sleeps."""

    def __init__(self) -> None:
        self.current = START
        self.slept: list[float] = []

    def now(self) -> datetime:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.current += timedelta(seconds=seconds)


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(cli, "rome_now", fake.now)
    monkeypatch.setattr(cli.time, "sleep", fake.sleep)
    return fake


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """HTTP retries must not slow the suite down."""
    original = Http.__init__

    def init(self: Http, **kwargs: Any) -> None:
        kwargs.setdefault("sleep", lambda _seconds: None)
        original(self, **kwargs)

    monkeypatch.setattr(Http, "__init__", init)


@pytest.fixture
def rsps() -> Iterator[responses.RequestsMock]:
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    for key in list(os.environ):
        if key.startswith("SANITA_ER_"):
            monkeypatch.delenv(key)
    values = {
        "SANITA_ER_CONFIG_DIR": str(tmp_path / "config"),
        "SANITA_ER_STATE_DIR": str(tmp_path / "state"),
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return values


@dataclass
class Result:
    code: int
    out: str
    err: str

    @property
    def json(self) -> Any:
        return json.loads(self.out)

    @property
    def lines(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.out.splitlines() if line.strip()]

    @property
    def error(self) -> dict[str, Any]:
        return json.loads(self.err.strip().splitlines()[-1])["error"]


@pytest.fixture
def run(env: dict[str, str], capsys: pytest.CaptureFixture[str]) -> Callable[..., Result]:
    def invoke(*args: str) -> Result:
        code = cli.run(list(args))
        captured = capsys.readouterr()
        return Result(code, captured.out, captured.err)

    return invoke


@pytest.fixture
def store(env: dict[str, str]) -> SessionStore:
    return SessionStore(cfg.session_path(env))


@pytest.fixture
def signed_in(store: SessionStore, clock: Clock) -> SessionStore:
    """A saved session with a recognisable fake cookie value."""
    store.new(
        [
            {
                "name": "JSESSIONID",
                "value": SECRET_COOKIE,
                "domain": "www.cupweb.it",
                "path": "/cup_web_regionale/",
            }
        ],
        clock.now(),
    )
    return store


# ---------------------------------------------------------------------- CUPWeb mocks


def mock_anonymous(
    rsps: responses.RequestsMock, page: str = "listaprenotazioni.htm", method: str = responses.GET
) -> None:
    """What CUPWeb does with a visitor who is not signed in: login, then the public home."""
    rsps.add(
        method,
        f"{BASE}/{page}",
        status=302,
        headers={"Location": "/cup_web_regionale/login.htm;jsessionid=ABC123"},
    )
    rsps.add(
        responses.GET,
        f"{BASE}/login.htm",
        status=302,
        headers={"Location": "main.htm;jsessionid=ABC123"},
    )
    rsps.add(responses.GET, f"{BASE}/main.htm", body=fixture_text("home_anonymous.html"))


def mock_page(rsps: responses.RequestsMock, page: str, body: str, *, post: bool = False) -> None:
    method = responses.POST if post else responses.GET
    rsps.add(method, f"{BASE}/{page}", body=body)


def mock_slots(rsps: responses.RequestsMock, fixture: str = "slots_step2.html") -> None:
    rsps.add(responses.POST, WIZARD, body=fixture_text(fixture))
