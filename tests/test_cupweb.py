"""The CUPWeb client: session checks, profile switching and the wizard fallback."""

from __future__ import annotations

import pytest
import responses

from sanita_er_cli import cupweb as cw
from sanita_er_cli import slots
from sanita_er_cli.config import Config
from sanita_er_cli.context import AppContext
from sanita_er_cli.errors import LoginRequired, UpstreamError, ValidationError
from sanita_er_cli.http import BASE_URL, Http
from sanita_er_cli.output import Printer
from sanita_er_cli.session import SessionStore

from .conftest import (
    BASE,
    WIZARD,
    Clock,
    acting_page,
    fixture_text,
    mock_anonymous,
    mock_page,
    mock_slots,
    mock_wizard,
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
    mock_wizard(rsps)
    mock_anonymous(rsps, "prenotazioneSpecialistica.htm", responses.POST)
    with pytest.raises(LoginRequired) as err:
        client.slots("080A00000000001")
    assert err.value.reason == "loginRequired"


def posted(rsps: responses.RequestsMock) -> list[str]:
    return [str(c.request.body) for c in rsps.calls if c.request.method == "POST"]


def test_slots_tick_the_row_of_the_prescription(
    client: cw.CupWeb, rsps: responses.RequestsMock
) -> None:
    """CUPWeb looks at the position of the row: the second prescription is not row 0."""
    mock_slots(rsps)
    page, raw = client.slots("080A00000000001")
    assert page.state == slots.STATE_OPEN and "Passo" in raw.text
    second = fixture_text("slots_step2.html").replace("080A00000000001", "080A00000000002")
    rsps.replace(responses.POST, WIZARD, body=second)
    client.slots("080A00000000002")
    first_body, second_body = posted(rsps)
    assert "listaImpegnative%5B0%5D.selezionata=on" in first_body
    assert "hid0=080A00000000001" in first_body and "_target1=Prenota" in first_body
    assert "listaImpegnative%5B1%5D.selezionata=on" in second_body
    assert "hid1=080A00000000002" in second_body


def test_an_answer_about_another_prescription_is_discarded(
    client: cw.CupWeb, rsps: responses.RequestsMock
) -> None:
    mock_slots(rsps)  # the answer is about ...001
    with pytest.raises(UpstreamError) as err:
        client.slots("080A00000000002")
    assert err.value.reason == "wrongPrescription"


def test_a_prescription_that_is_not_listed_is_never_posted(
    client: cw.CupWeb, rsps: responses.RequestsMock
) -> None:
    mock_slots(rsps)
    with pytest.raises(ValidationError) as err:
        client.slots("080A00000000009")
    assert err.value.reason == "unknownPrescription" and not posted(rsps)


def test_slots_stop_if_someone_else_is_active(
    client: cw.CupWeb, rsps: responses.RequestsMock
) -> None:
    mock_page(rsps, "prenotazioneSpecialistica.htm", acting_page("Persona Due"))
    with pytest.raises(UpstreamError) as err:
        client.slots("080A00000000001")
    assert err.value.reason == "wrongPerson" and not posted(rsps)


def test_unknown_page_is_asked_again(client: cw.CupWeb, rsps: responses.RequestsMock) -> None:
    mock_slots(rsps, "slots_unknown.html")
    rsps.add(responses.POST, WIZARD, body=fixture_text("slots_step2.html"))
    page, _ = client.slots("080A00000000001")
    assert page.state == slots.STATE_OPEN
    assert [c.request.method for c in rsps.calls] == ["GET", "POST", "GET", "POST"]


def test_unknown_twice_is_reported_as_unknown(
    client: cw.CupWeb, rsps: responses.RequestsMock
) -> None:
    mock_slots(rsps, "slots_unknown.html")
    page, _ = client.slots("080A00000000001")
    assert page.state == slots.STATE_UNKNOWN


def test_switching_person_is_checked_on_the_page(
    client: cw.CupWeb, rsps: responses.RequestsMock
) -> None:
    own = fixture_text("switch_links.html")
    mock_page(rsps, "prenotazione.htm", own)
    mock_page(rsps, "switchuser.htm", "ok")
    client.use_person(None)
    assert client.profile == "self" and len(rsps.calls) == 1
    # CUPWeb says ok but nothing changes: an error, not somebody else's data
    with pytest.raises(UpstreamError):
        client.use_person("due")
    rsps.replace(responses.GET, f"{BASE}/prenotazione.htm", body=own)
    mock_page(rsps, "prenotazione.htm", acting_page("Persona Due"))
    client.use_person("due")
    assert client.profile == "Persona Due"
    assert any("relazioneTutelaIndex=1" in c.request.url for c in rsps.calls)
    client.use_person("persona due")  # already there: nothing to switch
    assert client.profile == "Persona Due"


def test_going_back_to_yourself(client: cw.CupWeb, rsps: responses.RequestsMock) -> None:
    mock_page(rsps, "prenotazione.htm", acting_page("Persona Due"))
    mock_page(rsps, "prenotazione.htm", fixture_text("switch_links.html"))
    mock_page(rsps, "switchuser.htm", "ok")
    client.use_person(None)
    assert client.profile == "self"
    assert rsps.calls[1].request.url == f"{BASE}/switchuser.htm"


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
