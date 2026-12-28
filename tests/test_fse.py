"""The FSE: session renewal, acting for others, reads, and changes that need a confirmation.

Every person, prescription and code here is invented.
"""

from __future__ import annotations

import base64
import json
import os
import stat
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import requests
import responses

from sanita_er_cli import config as cfg
from sanita_er_cli import cup
from sanita_er_cli.errors import (
    LoginRequired,
    PolicyError,
    UpstreamError,
    ValidationError,
)
from sanita_er_cli.fse import CUP_API, FSE_API, HOST, Fse, Tokens, TokenStore

from .conftest import NRE, SELF_CF, START, Clock, Result, fake_token

Run = Callable[..., Result]
OTHER_CF = "BBBBBB00B00B000B"
ENDED_CF = "CCCCCC00C00C000C"
F = HOST + FSE_API
C = HOST + CUP_API
REFRESH = f"{F}/authentication/refresh"
OK = {"response": {"success": True, "messaggio": [], "status": 200}}


@pytest.fixture
def tokens(env: dict[str, str]) -> TokenStore:
    store = TokenStore(cfg.fse_session_path(env))
    store.save(Tokens(fake_token(600), fake_token(3600), SELF_CF, "dev", "tab", "now"))
    return store


def client(store: TokenStore, clock: Clock) -> Fse:
    return Fse(store, clock=lambda: clock.now().timestamp(), sleep=lambda _s: None)


def delegation(cf: str, name: str, surname: str, status: str = "ATTIVO") -> dict[str, Any]:
    return {
        "stato": status,
        "codiceFiscale": SELF_CF,
        "profilo": {"codice": "COMPLETO", "descrizione": "Accesso completo"},
        "richiedente": {"nome": name, "cognome": surname, "codiceFiscale": cf},
    }


@pytest.fixture
def people(rsps: responses.RequestsMock) -> None:
    rsps.add(
        responses.GET,
        f"{F}/profilo/tutelati",
        json={
            "deleghe": [
                delegation(OTHER_CF, "PERSONA", "DUE"),
                delegation(ENDED_CF, "PERSONA", "TRE", "REVOCATA"),
            ],
            **OK,
        },
    )


def prescription(cf: str = SELF_CF) -> dict[str, Any]:
    return {
        "datiAmministrativi": {
            "numeroRicetta": NRE,
            "codiceSoleRicetta": "SOLE1",
            "impegnativaDema": True,
            "codiceAutenticazione": "SECRETAUTH",
            "dataRicetta": "2026-10-30",
            "descrizioneGradoUrgenza": "Differibile",
            "descrizioneQuesitoDiagnostico": "quesito riservato",
            "listaPrestazioni": [{"codice": "1", "descrizione": "VISITA DI ESEMPIO"}],
            "datiAnagraficiAssistitoRicetta": {
                "codiceFiscale": cf,
                "sesso": "F",
                "dataNascita": "1980-01-01",
                "auslAssistenza": "080104",
            },
        }
    }


def mock_prescriptions(rsps: responses.RequestsMock, cf: str = SELF_CF) -> None:
    rsps.add(
        responses.GET, f"{C}/assistiti/impegnative", json={"listaImpegnative": [prescription(cf)]}
    )


def sent(rsps: responses.RequestsMock, method: str, url: str) -> list[Any]:
    return [
        c.request
        for c in rsps.calls
        if c.request.method == method and c.request.url.split("?")[0] == url
    ]


# ---------------------------------------------------------------------- session


def test_the_rotated_pair_is_saved_before_it_is_used(
    rsps: responses.RequestsMock, tokens: TokenStore, clock: Clock
) -> None:
    clock.sleep(590)
    new = {"accessToken": fake_token(1200, "new"), "refreshToken": fake_token(3600, "new")}
    rsps.add(responses.GET, REFRESH, json=new)
    rsps.add(responses.GET, f"{F}/menu/elenco", status=500)
    old_refresh = tokens.load().refresh  # type: ignore[union-attr]
    with pytest.raises(UpstreamError):
        client(tokens, clock).call("documents.menu")
    saved = tokens.load()
    assert saved is not None and saved.access == new["accessToken"]
    assert saved.refresh == new["refreshToken"]
    if os.name == "posix":  # Windows has no such permissions
        assert stat.S_IMODE(tokens.path.stat().st_mode) == 0o600
    assert sent(rsps, "GET", REFRESH)[0].headers["X-Refresh"] == old_refresh
    last = sent(rsps, "GET", f"{F}/menu/elenco")[-1].headers
    assert last["Authorization"] == "Bearer " + new["accessToken"] and "X-Refresh" not in last
    assert not list(tokens.path.parent.glob("*.lock"))


def test_a_pair_renewed_by_another_command_is_reused(
    rsps: responses.RequestsMock, tokens: TokenStore, clock: Clock
) -> None:
    fse = client(tokens, clock)
    assert fse.tokens
    clock.sleep(590)
    other = Tokens(fake_token(1200, "x"), fake_token(3600, "x"), SELF_CF, "dev", "tab", "now")
    tokens.save(other)
    fse.renew()
    assert fse.tokens.access == other.access and not rsps.calls


def test_expired_sessions(rsps: responses.RequestsMock, tokens: TokenStore, clock: Clock) -> None:
    clock.sleep(4000)
    with pytest.raises(LoginRequired):
        client(tokens, clock).call("documents.menu")
    assert not rsps.calls
    clock.current = START + timedelta(seconds=700)
    rsps.add(responses.GET, REFRESH, status=401)
    with pytest.raises(LoginRequired):
        client(tokens, clock).call("documents.menu")


def test_401_renews_once(rsps: responses.RequestsMock, tokens: TokenStore, clock: Clock) -> None:
    rsps.add(responses.GET, f"{F}/menu/elenco", status=401)
    pair = {"accessToken": fake_token(900, "n"), "refreshToken": fake_token(3600, "n")}
    rsps.add(responses.GET, REFRESH, json=pair)
    with pytest.raises(LoginRequired):
        client(tokens, clock).call("documents.menu")
    assert len(sent(rsps, "GET", REFRESH)) == 1


def test_missing_and_corrupt_sessions(run: Run, env: dict[str, str]) -> None:
    result = run("documents", "list")
    assert result.code == 2 and "auth login" in result.error["hint"]
    path = cfg.fse_session_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    assert run("documents", "list").code == 3
    assert run("auth", "logout").json["removedLocalSession"] is True


def test_auth_status(run: Run, rsps: responses.RequestsMock, tokens: TokenStore) -> None:
    rsps.add(responses.GET, f"{F}/profilo/elencoFunzionalitaAccessibili", json=OK)
    result = run("auth", "status")
    assert result.json["fse"]["loggedIn"] is True
    saved = tokens.load()
    assert saved is not None and saved.access not in result.out and SELF_CF not in result.out


# ---------------------------------------------------------------------- the closed list of calls


def test_unknown_and_unconfirmed_operations_are_refused(
    rsps: responses.RequestsMock, tokens: TokenStore, clock: Clock
) -> None:
    fse = client(tokens, clock)
    for name in ("celiac.new_code", "cup.book", "cup.cancel", "documents.note"):
        with pytest.raises(PolicyError):
            fse.call(name, path={"id": "1"}, body={})
    with pytest.raises(ValidationError):
        fse.call("documents.show", path={"id": "../profilo"})
    assert not rsps.calls


def test_refusals_and_odd_answers(
    rsps: responses.RequestsMock, tokens: TokenStore, clock: Clock
) -> None:
    fse = client(tokens, clock)
    url = f"{F}/menu/elenco"
    refusal = {"response": {"success": False, "messaggio": [{"descrizione": "Non disponibile"}]}}
    rsps.add(responses.GET, url, json=refusal)
    rsps.add(responses.GET, url, body="<html>", content_type="text/html")
    rsps.add(responses.GET, url, json=[])
    rsps.add(responses.GET, url, status=302, headers={"Location": "https://evil.example/"})
    for expected in ("Non disponibile", "not JSON", "Unexpected", "302"):
        with pytest.raises(UpstreamError, match=expected):
            fse.call("documents.menu")
    assert all(c.request.url.startswith(HOST) for c in rsps.calls)  # redirects are not followed


# ---------------------------------------------------------------------- acting for others


def test_acting_for_someone_uses_their_code(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore, people: None
) -> None:
    rsps.add(responses.GET, f"{F}/documenti/elenco", json={"results": [], "totalCount": 0})
    data = run("documents", "list", "--as", "due").json
    assert data["actingAs"] == "PERSONA DUE"
    assert sent(rsps, "GET", f"{F}/documenti/elenco")[0].headers["X-User-Cf"] == OTHER_CF
    assert run("documents", "list").json["actingAs"] == "self"
    assert sent(rsps, "GET", f"{F}/documenti/elenco")[1].headers["X-User-Cf"] == SELF_CF


@pytest.mark.parametrize("who", ["tre", "nobody", ENDED_CF, "1", "", "perso"])
def test_only_active_delegations_can_be_used(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore, people: None, who: str
) -> None:
    assert run("documents", "list", "--as", who).code == 3
    assert not sent(rsps, "GET", f"{F}/documenti/elenco")


def test_delegations_list(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore, people: None
) -> None:
    result = run("delegations", "list")
    assert result.json["delegations"] == [{"name": "PERSONA DUE", "access": "Accesso completo"}]
    assert OTHER_CF not in result.out
    assert OTHER_CF in run("delegations", "list", "--full").out


# ---------------------------------------------------------------------- documents


def document(number: int, day: str, link: bool = True) -> dict[str, Any]:
    return {
        "id": number,
        "dataEmissione": f"{day}T08:00:00",
        "tipoDocumento": {"descrizione": "Referto / di prova"},
        "origine": "SOLE",
        "visibilita": {"codice": "TUTTI"},
        "preferito": False,
        "archiviato": False,
        "link": f"/api/documenti/file?id={number}&origine=SOLE" if link else None,
    }


def test_documents_are_paged_and_dates_checked_here_too(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore
) -> None:
    url = f"{F}/documenti/elenco"
    first = [document(i, "2026-05-01") for i in range(50)]
    rsps.add(responses.GET, url, json={"results": first, "totalCount": 52})
    second = [document(50, "2026-05-02"), document(51, "2011-01-01")]
    rsps.add(responses.GET, url, json={"results": second, "totalCount": 52})
    data = run("documents", "list", "-c", "referti", "--from", "2026-01-01", "-n", "99").json
    assert data["count"] == 51 and "truncated" not in data
    query = sent(rsps, "GET", url)[1].url
    assert "from=51" in query and "idMenu=REFERTI" in query
    assert "dal=2026-01-01T00%3A00%3A00" in query


def test_download_is_private_and_never_overwrites(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore, tmp_path: Path
) -> None:
    rsps.add(responses.GET, f"{F}/documenti/7", json={"documento": document(7, "2026-05-01")})
    file = {"bytes": base64.b64encode(b"%PDF").decode(), "filename": "../../x.pdf"}
    rsps.add(responses.GET, f"{F}/documenti/file", json={"file": file})
    names = []
    for _ in range(2):
        result = run("documents", "download", "7", "-o", str(tmp_path / "out"))
        path = Path(result.json["files"][0]["file"])
        assert path.read_bytes() == b"%PDF" and path.parent == tmp_path / "out"
        if os.name == "posix":  # Windows has no such permissions
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        names.append(path.name)
    assert names == ["2026-05-01_referto-di-prova_7.pdf", "2026-05-01_referto-di-prova_7-1.pdf"]


def test_download_all_reports_what_failed(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore, tmp_path: Path
) -> None:
    rows = [document(1, "2026-05-01"), document(2, "2026-05-01"), document(3, "2026-05-01", False)]
    rsps.add(responses.GET, f"{F}/documenti/elenco", json={"results": rows, "totalCount": 3})
    good = {"file": {"bytes": base64.b64encode(b"ok").decode(), "contentType": "application/pdf"}}
    rsps.add(responses.GET, f"{F}/documenti/file", json=good)
    rsps.add(responses.GET, f"{F}/documenti/file", json={"file": None})
    result = run("documents", "download", "--all", "-o", str(tmp_path))
    assert result.code == 1 and result.error["reason"] == "partialDownload"
    assert result.json["count"] == 1 and result.json["failed"][0]["id"] == 2
    assert run("documents", "download").code == 3


def test_a_link_to_another_place_is_not_followed(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore
) -> None:
    odd = {**document(7, "2026-05-01"), "link": "https://evil.example/file?id=7"}
    rsps.add(responses.GET, f"{F}/documenti/7", json={"documento": odd})
    assert run("documents", "download", "7").code == 1
    assert all(c.request.url.startswith(HOST) for c in rsps.calls)


# ---------------------------------------------------------------------- account


def test_profile_hides_contacts_unless_asked(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore
) -> None:
    person = {
        "nome": "PERSONA",
        "cognome": "UNO",
        "codiceFiscale": SELF_CF,
        "email": "a@example.it",
        "medici": [{"nome": "M", "cognome": "E", "ambulatori": [{"lunedi": "8-10"}]}],
        "consultazione": {"consenso": True},
    }
    rsps.add(responses.GET, f"{F}/profilo/datiAssistito", json={"assistito": person})
    short = run("profile", "show")
    assert short.json["doctors"][0]["surgeries"] == [{"monday": "8-10"}]
    assert short.json["consents"] == {"consultation": True}
    assert SELF_CF not in short.out and "example.it" not in short.out
    assert run("profile", "show", "--full").json["email"] == "a@example.it"


def test_activity_payments_and_receipt(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore, tmp_path: Path
) -> None:
    rsps.add(
        responses.GET,
        f"{F}/notifiche/elencoOperazioni",
        json={"results": [{"data": "d", "azione": "a", "tipo": "t"}], "totalCount": 9},
    )
    activity = run("activity", "list", "-n", "1", "--from", "-7d").json
    assert activity["total"] == 9 and activity["truncated"] is True
    assert "dal=2026-10-26T00%3A00%3A00" in rsps.calls[-1].request.url
    payment = {
        "codicePagamento": "P1",
        "importoTotale": 3615,
        "dataTransazione": "2026-01-02T10:00",
    }
    rsps.add(responses.GET, f"{F}/pagamenti", json={"results": [payment], "totalCount": 1})
    assert run("payments", "list").json["payments"][0]["amount"] == "36.15"
    file = {"bytes": base64.b64encode(b"r").decode(), "filename": "r.pdf"}
    rsps.add(responses.POST, f"{F}/pagamenti/ricevuta", json={"result": file})
    assert run("payments", "receipt", "P1", "-o", str(tmp_path)).json["bytes"] == 1
    assert run("payments", "receipt", "P2").code == 3


# ---------------------------------------------------------------------- prescriptions and slots


def test_prescriptions_never_show_the_authentication_code(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore
) -> None:
    mock_prescriptions(rsps)
    result = run("prescriptions", "list", "--kind", "specialist")
    assert result.json["prescriptions"][0]["nre"] == NRE
    assert "riservato" not in result.out
    full = run("prescriptions", "list", "--kind", "specialist", "--full")
    assert "riservato" in full.out and "SECRETAUTH" not in full.out


def test_slots_across_authorities(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore
) -> None:
    mock_prescriptions(rsps)
    url = f"{C}/primedisponibilita"
    slot = {
        "struttura": {"descrizione": "OSPEDALE DI PROVA"},
        "unitaErogante": {"descrizione": "Ambulatorio"},
        "azienda": {"codiceAzienda": "080104"},
        "dataDisponibilita": "2026-11-12",
        "codiceDisponibilita": "syn-1",
    }
    rsps.add(responses.POST, url, json={"listaDisponibilita": [slot]})
    rsps.add(responses.POST, url, status=404)
    rsps.add(responses.POST, url, status=400)
    data = run("slots", NRE, "-a", "modena", "-a", "imola", "-a", "parma").json
    assert data["slots"][0]["daysFromToday"] == 10 and "slotCode" not in data["slots"][0]
    assert [f["authority"] for f in data["failed"]] == ["AUSL DI PARMA"]
    assert data["bookingUrl"] == cup.BOOKING_URL
    body = json.loads(sent(rsps, "POST", url)[0].body)
    assert body["prenotazione"] is False and body["sessoAssistito"] == "female"
    assert run("slots", NRE, "-a", "parma").code == 1  # nobody answered: not an empty list
    refused = run("slots", NRE, "-a", "modena", "-p", "MO")
    assert refused.error["reason"] == "filterNotSupported"


def test_authority_names() -> None:
    assert cup.authority_codes(("Modena", "reggio emilia", "080104")) == ["080104", "080103"]
    assert len(cup.authority_codes(("all",))) == 8
    for bad in ("ausl", "milano", ""):
        with pytest.raises(ValidationError):
            cup.authority_codes((bad,))


def booking(day: str, **extra: Any) -> dict[str, Any]:
    return {
        "codicePrenotazione": "S1.1",
        "codicePrenotazioneAziendale": "A1",
        "tipoPrenotazione": "ALTRO",
        "allegatoA": "/api/v1/prenotazioni/S1.1/documento?tipoDocumento=1",
        "listaDatiAmministrativi": [{"numeroRicetta": NRE}],
        "disponibilita": {
            "azienda": {"codiceAzienda": "080104"},
            "dataDisponibilita": f"{day}T09:30:00",
        },
        **extra,
    }


def test_bookings_history_and_document(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore, tmp_path: Path
) -> None:
    url = f"{C}/assistiti/prenotazioni"
    rows = [booking("2026-01-01"), booking("2026-12-01")]
    rsps.add(responses.GET, url, json={"listaPrenotazioni": rows})
    data = run("bookings", "history", "-a", "modena").json
    assert [b["date"] for b in data["history"]] == ["2026-01-01"]
    assert len(run("bookings", "list", "-a", "modena").json["bookings"]) == 2
    rsps.add(
        responses.GET,
        f"{C}/prenotazioni/S1.1/documento",
        body=b"%PDF",
        content_type="application/pdf",
    )
    saved = run("bookings", "document", "A1", "-a", "modena", "-o", str(tmp_path)).json
    assert saved["bytes"] == 4
    assert rsps.calls[-1].request.headers["X-Ricetta-Number"] == NRE
    assert run("bookings", "document", "A9", "-a", "modena").code == 3


# ---------------------------------------------------------------------- changes


SLOT = {
    "codiceDisponibilita": "D1",
    "azienda": {"codiceAzienda": "080104", "descrizioneAzienda": "AUSL DI MODENA"},
    "struttura": {"codice": "S", "descrizione": "OSPEDALE DI PROVA"},
    "unitaErogante": {"codice": "U", "descrizione": "Ambulatorio", "comune": "MODENA"},
    "dataDisponibilita": "2026-11-12T09:30:00",
    "avvertenzeAssistito": "Presentarsi a digiuno",
    "listaPrestazioni": [{"codice": "1", "descrizione": "VISITA DI ESEMPIO"}],
}
CONTACTS = ("--phone", "3330000000", "--email", "a@example.it")


@pytest.fixture
def changes_on(env: dict[str, str]) -> None:
    path = cfg.config_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[changes]\nenabled = true\n", encoding="utf-8")


def plan_booking(run: Run, rsps: responses.RequestsMock) -> Result:
    mock_prescriptions(rsps)
    rsps.add(responses.POST, f"{C}/disponibilita", json={"disponibilita": [SLOT]})
    shown = run("appointments", NRE, "-a", "modena").json["appointments"][0]
    assert (shown["time"], shown["slotCode"]) == ("09:30", "D1")
    return run("book", NRE, "--slot", "D1", *CONTACTS)


def test_changes_are_off_by_default(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore, env: dict[str, str]
) -> None:
    plan = plan_booking(run, rsps).json
    assert plan["changesEnabled"] is False and "[changes]" in plan["next"]
    refused = run("confirm", plan["confirmationCode"])
    assert refused.code == 4 and refused.error["reason"] == "changesDisabled"
    assert not sent(rsps, "POST", f"{C}/prenotazioni")
    path = cfg.config_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    for wrong in ('[changes]\nenabled = "true"\n', "[changes]\nenabled = 1\n", "changes = true\n"):
        path.write_text(wrong, encoding="utf-8")
        assert run("confirm", plan["confirmationCode"]).code == 3
    # The refusals did not use up the plan.
    path.write_text("[changes]\nenabled = true\n", encoding="utf-8")
    rsps.add(responses.POST, f"{C}/prenotazioni", json={"prenotazione": [], **OK})
    assert run("confirm", plan["confirmationCode"]).code == 0


@pytest.mark.usefixtures("changes_on")
def test_book_sends_nothing_and_confirm_sends_the_plan_once(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore
) -> None:
    plan = plan_booking(run, rsps)
    assert plan.json["sent"] is False
    assert plan.json["plan"]["appointment"]["warnings"] == "Presentarsi a digiuno"
    assert "SECRETAUTH" not in plan.out
    assert not sent(rsps, "POST", f"{C}/prenotazioni")

    made = {"prenotazione": [{"codicePrenotazioneAziendale": "A1"}], **OK}
    rsps.add(responses.POST, f"{C}/prenotazioni", json=made)
    code = plan.json["confirmationCode"]
    assert run("confirm", code).json["bookingCodes"] == ["A1"]
    again = run("confirm", code)
    assert again.code == 4 and again.error["reason"] == "unknownPlan"
    (request,) = sent(rsps, "POST", f"{C}/prenotazioni")
    body = json.loads(request.body)
    assert body["listaDisponibilita"][0]["codiceDisponibilita"] == "D1"
    assert body["codiceFiscale"] == SELF_CF
    assert body["datiContatto"] == {"telefono": "3330000000", "eMail": "a@example.it"}


@pytest.mark.parametrize("failure", [{"status": 502}, {"body": requests.ReadTimeout()}])
@pytest.mark.usefixtures("changes_on")
def test_a_change_is_never_repeated(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore, failure: dict[str, Any]
) -> None:
    code = plan_booking(run, rsps).json["confirmationCode"]
    rsps.add(responses.POST, f"{C}/prenotazioni", **failure)
    result = run("confirm", code)
    assert result.code == 1 and result.error["reason"] == "outcomeUnknown"
    assert len(sent(rsps, "POST", f"{C}/prenotazioni")) == 1
    assert run("confirm", code).code == 4


@pytest.mark.usefixtures("changes_on")
def test_plans_and_slots_expire(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore, clock: Clock
) -> None:
    code = plan_booking(run, rsps).json["confirmationCode"]
    clock.sleep(601)
    tokens.save(Tokens(fake_token(1800), fake_token(3600), SELF_CF, "", "", "now"))
    assert run("confirm", code).error["reason"] == "expiredPlan"
    assert run("book", NRE, "--slot", "D1", *CONTACTS).error["reason"] == "unknownSlot"
    assert run("confirm", "../../x").code == 3
    assert not sent(rsps, "POST", f"{C}/prenotazioni")


def test_a_slot_shown_for_one_person_cannot_be_booked_for_another(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore, people: None
) -> None:
    plan_booking(run, rsps)
    result = run("book", NRE, "--slot", "D1", "--as", "due", *CONTACTS)
    assert result.error["reason"] == "unknownSlot"


@pytest.mark.usefixtures("changes_on")
def test_a_plan_is_void_if_the_delegation_ends(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore
) -> None:
    url = f"{F}/profilo/tutelati"
    rsps.add(responses.GET, url, json={"deleghe": [delegation(OTHER_CF, "PERSONA", "DUE")]})
    plan = run("documents", "request-export", "--from", "2026-01-01", "--as", "due").json
    assert plan["plan"]["for"] == "PERSONA DUE"
    rsps.replace(responses.GET, url, json={"deleghe": []})
    assert run("confirm", plan["confirmationCode"]).code == 3
    assert not sent(rsps, "POST", f"{F}/documenti/prenotazioneScaricoMassivo")


@pytest.mark.usefixtures("changes_on")
def test_cancel(run: Run, rsps: responses.RequestsMock, tokens: TokenStore) -> None:
    url = f"{C}/assistiti/prenotazioni"
    rsps.add(responses.GET, url, json={"listaPrenotazioni": [booking("2026-12-01")]})
    args = ("bookings", "cancel", "A1", "-a", "modena", "--email", "a@example.it")
    plan = run(*args).json
    assert plan["plan"]["action"].startswith("CANCEL")
    rsps.add(responses.DELETE, f"{C}/prenotazioni/A1/annulla", json=OK)
    assert run("confirm", plan["confirmationCode"]).json["done"] is True
    request = rsps.calls[-1].request
    assert request.method == "DELETE" and "tipoPrenotazione=ALTRO" in request.url
    assert request.headers["X-User-Email"] == "a@example.it"
    locked = booking("2026-12-01", listaFunzionalitaDisabilitate=["CN"])
    rsps.replace(responses.GET, url, json={"listaPrenotazioni": [locked]})
    assert run(*args).error["reason"] == "notCancellable"


@pytest.mark.usefixtures("changes_on")
def test_waiting_lists(run: Run, rsps: responses.RequestsMock, tokens: TokenStore) -> None:
    mock_prescriptions(rsps)
    url = f"{C}/assistiti/preliste"
    rsps.add(responses.GET, url, json={"listaPreliste": [{"codicePrelista": "L1"}]})
    assert run("waitlists", "list", "-a", "modena").json["waitlists"][0]["code"] == "L1"
    join = run("waitlists", "join", NRE, "-a", "modena", *CONTACTS).json
    rsps.add(responses.POST, f"{C}/preliste", json=OK)
    assert run("confirm", join["confirmationCode"]).code == 0
    leave = run("waitlists", "leave", "L1", "-a", "modena", "--email", "a@example.it").json
    rsps.add(responses.DELETE, f"{C}/preliste/L1/annulla", json=OK)
    assert run("confirm", leave["confirmationCode"]).code == 0
    assert run("waitlists", "leave", "L2", "-a", "modena").code == 3
    assert run("waitlists", "join", NRE, "-a", "all").code == 3


@pytest.mark.usefixtures("changes_on")
def test_document_changes(run: Run, rsps: responses.RequestsMock, tokens: TokenStore) -> None:
    rsps.add(responses.GET, f"{F}/documenti/7", json={"documento": document(7, "2026-05-01")})
    mark = run("documents", "mark", "7", "--archived").json
    rsps.add(responses.POST, f"{F}/documenti/modificaAttributi", json=OK)
    assert run("confirm", mark["confirmationCode"]).code == 0
    body = json.loads(rsps.calls[-1].request.body)
    assert body["archiviato"] is True and body["preferito"] is False
    assert body["codiceVisibilita"] == "TUTTI"  # never touched
    note = run("documents", "note", "7", "portare al medico").json
    rsps.add(responses.PUT, f"{F}/documenti/7/note", json=OK)
    assert run("confirm", note["confirmationCode"]).code == 0
    assert run("documents", "mark", "7").code == 3


def test_contacts_come_from_the_profile(
    run: Run, rsps: responses.RequestsMock, tokens: TokenStore
) -> None:
    mock_prescriptions(rsps)
    rsps.add(responses.GET, f"{F}/profilo/datiAssistito", json={"assistito": {"email": "a@b.it"}})
    result = run("waitlists", "join", NRE, "-a", "modena")
    assert result.code == 3 and "--phone" in result.error["hint"]


def test_a_busy_session_is_reported_and_a_stale_lock_removed(tokens: TokenStore) -> None:
    with tokens.lock(), pytest.raises(UpstreamError) as err, tokens.lock(timeout=0.05):
        pass
    assert err.value.reason == "sessionBusy"
    stale = tokens.path.with_name(tokens.path.name + ".lock")
    stale.touch()
    os.utime(stale, (1, 1))
    with tokens.lock(timeout=0.05):
        assert stale.exists()
    assert not stale.exists()


def test_download_folder_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from sanita_er_cli.commands.documents import download

    monkeypatch.setenv("SANITA_ER_DOWNLOAD_DIR", "somewhere")
    assert str(download.make_context("download", ["1"]).params["out"]) == "somewhere"
