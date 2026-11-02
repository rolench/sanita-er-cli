"""The CUPWeb client: session checks, profile switching and the wizard fallback."""

from __future__ import annotations

import pytest
import responses

from sanita_er_cli import cupweb as cw
from sanita_er_cli import slots
from sanita_er_cli.config import Config
from sanita_er_cli.context import AppContext
from sanita_er_cli.errors import LoginRequired
from sanita_er_cli.http import BASE_URL, Http
from sanita_er_cli.output import Printer
from sanita_er_cli.session import SessionStore

from .conftest import (
    BASE,
    WIZARD,
    Clock,
    fixture_text,
    mock_anonymous,
    mock_page,
    mock_slots,
)


@pytest.fixture
def client(signed_in: SessionStore, clock: Clock) -> cw.CupWeb:
    app = AppContext(
        config=Config(),
        printer=Printer("json"),
        clock=clock.now,
        sleep=clock.sleep,
    )
    app.__dict__["store"] = signed_in
    client = app.cupweb
    client.attach()
    return client


def test_is_anonymous_by_redirect_and_by_landing_page(rsps: responses.RequestsMock) -> None:
    mock_anonymous(rsps)
    assert cw.is_anonymous(Http().get(f"{BASE_URL}/listaprenotazioni.htm"))
    rsps.reset()
    mock_page(rsps, "main.htm", fixture_text("home_anonymous.html"))
    assert cw.is_anonymous(Http().get(f"{BASE_URL}/main.htm"))
    rsps.reset()
    mock_page(rsps, "listaprenotazioni.htm", fixture_text("bookings.html"))
    assert not cw.is_anonymous(Http().get(f"{BASE_URL}/listaprenotazioni.htm"))


def test_check_session(client: cw.CupWeb, rsps: responses.RequestsMock) -> None:
    mock_page(rsps, "listaprenotazioni.htm", fixture_text("bookings.html"))
    assert client.check_session() is True
    rsps.reset()
    mock_anonymous(rsps)
    assert client.check_session() is False


def test_expired_session_raises_login_required(
    client: cw.CupWeb, rsps: responses.RequestsMock
) -> None:
    mock_anonymous(rsps, "prenotazioneSpecialistica.htm", responses.POST)
    with pytest.raises(LoginRequired) as err:
        client.slots("080A00000000001")
    assert err.value.reason == "loginRequired"


def test_slots_posts_the_first_wizard_step(client: cw.CupWeb, rsps: responses.RequestsMock) -> None:
    mock_slots(rsps)
    page, raw = client.slots("080A00000000001")
    assert page.state == slots.STATE_OPEN and "Passo" in raw.text
    body = rsps.calls[0].request.body
    assert "hid0=080A00000000001" in body and "_target1=Prenota" in body
    assert "listaImpegnative%5B0%5D.selezionata=on" in body


def test_unknown_page_resets_the_wizard_and_asks_again(
    client: cw.CupWeb, rsps: responses.RequestsMock
) -> None:
    rsps.add(responses.POST, WIZARD, body=fixture_text("slots_unknown.html"))
    rsps.add(responses.GET, WIZARD, body=fixture_text("recipes_list.html"))
    rsps.add(responses.POST, WIZARD, body=fixture_text("slots_step2.html"))
    page, _ = client.slots("080A00000000001")
    assert page.state == slots.STATE_OPEN
    assert [c.request.method for c in rsps.calls] == ["POST", "GET", "POST"]


def test_unknown_twice_is_reported_as_unknown(
    client: cw.CupWeb, rsps: responses.RequestsMock
) -> None:
    rsps.add(responses.POST, WIZARD, body=fixture_text("slots_unknown.html"))
    rsps.add(responses.GET, WIZARD, body=fixture_text("recipes_list.html"))
    page, _ = client.slots("080A00000000001")
    assert page.state == slots.STATE_UNKNOWN


def test_profile_switching(client: cw.CupWeb, rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE}/switchuser.htm", body=fixture_text("bookings.html"))
    client.use_profile(None)  # already acting for the account holder: nothing to do
    assert len(rsps.calls) == 0
    client.use_profile(1)
    assert client.profile == "1"
    assert "relazioneTutelaIndex=1" in rsps.calls[0].request.url
    client.use_profile(1)  # same profile again: no new request
    assert len(rsps.calls) == 1
    with pytest.raises(LoginRequired) as err:
        client.use_profile(None)
    assert err.value.reason == "switchBackUnsupported"


def test_unknown_profile_may_be_switched_to_self(client: cw.CupWeb) -> None:
    assert client.data is not None
    client.data.profile = "unknown"
    client.use_profile(None)  # nothing known about the session: allowed, nothing sent


def test_delegations_from_switch_links(client: cw.CupWeb, rsps: responses.RequestsMock) -> None:
    mock_page(rsps, "main.htm", fixture_text("switch_links.html"))
    assert client.delegations() == [
        {"index": 0, "label": "Persona Uno"},
        {"index": 1, "label": "Persona Due"},
    ]


def test_delegations_empty(client: cw.CupWeb, rsps: responses.RequestsMock) -> None:
    mock_page(rsps, "main.htm", fixture_text("bookings_empty.html"))
    mock_page(rsps, "prenotazione.htm", fixture_text("bookings_empty.html"))
    assert client.delegations() == []


def test_persist_saves_rotated_cookies_and_time(
    client: cw.CupWeb, rsps: responses.RequestsMock, signed_in: SessionStore, clock: Clock
) -> None:
    rsps.add(
        responses.GET,
        f"{BASE}/listaprenotazioni.htm",
        body=fixture_text("bookings.html"),
        headers={"Set-Cookie": "JSESSIONID=ROTATED; Path=/cup_web_regionale/; Secure; HttpOnly"},
    )
    clock.sleep(600)
    client.check_session()
    client.persist()
    saved = signed_in.require()
    assert saved.cookies[0]["value"] == "ROTATED"
    assert saved.validated_at != saved.saved_at
