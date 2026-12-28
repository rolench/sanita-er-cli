"""The CAU: hours in free text, distances, pages. Same markup as the guide, invented content."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime

import pytest
import requests
import responses

from sanita_er_cli import cau
from sanita_er_cli.errors import ValidationError
from tests.conftest import Result

Run = Callable[..., Result]
DAILY = "<p>Tutti i giorni dalle ore 08.00 alle 20.00.</p>"
NIGHT = "lun-ven: dalle 14 alle 8 (del mattino seguente);\nsab, dom e giorni festivi: attivo h/24"
FROM_EIGHT = (
    "Lun: aperto 24 ore su 24 (dalle 8.00 alle 8.00 del giorno seguente);\n"
    "da martedì a sabato: dalle 9.00 alle 22.00;\ndom: dalle 8.00 alle 22.00"
)
WORKDAYS = "Ore 20.00-24.00 nei giorni feriali.\nOre 8.00-24.00 nei giorni festivi e prefestivi"
MIXED = (
    "lunedì, mercoledì, venerdì: 8.00-14.00\nmartedì e giovedì: 14.00-20.00\n"
    "sabato, domenica, festivi e prefestivi: 8.00-20.00.\n"
    "Nei giorni di apertura pomeridiana, a partire dalle ore 19.00, il personale valuterà"
)
LAST_ENTRY = (
    "da lun a dom: 8.00-22.00 (ultima accettazione alle 20.00)\n"
    "dalle 20.00 alle 8.00 contattare la Continuità assistenziale allo 000 0000"
)
BY_PHONE = "da lun a dom: 8.00-24.00 accesso diretto; 24.00-8.00 è necessario telefonare al 000"
TWO_LINES = (
    "Giorni feriali dal lunedì al venerdì:\nmedici, dalle 8.00 alle 14.00;\n"
    "equipe, ambulatorio n°16, dalle 14.00 alle 20.00.\n"
    "Giorni festivi, sabato e domenica:\nequipe, dalle 8.00 alle 20.00"
)


# 2026-12-21 is a Monday; Christmas is a Friday
@pytest.mark.parametrize(
    ("text", "when", "state", "until"),
    [
        ("24 ore su 24", "2026-12-25 03:00", "open", None),
        ("Aperto h 24", "2026-12-23 03:00", "open", None),
        ("tutti i giorni compresi i festivi 8.00 - 20.00", "2026-12-25 10:00", "open", "20:00"),
        ("tutti i giorni dalle 8.00 alle 20.00", "2026-12-23 20:00", "closed", None),
        ("dalle ore 8.00 alle ore 20.00, 7 giorni su 7", "2026-12-27 08:00", "open", "20:00"),
        (NIGHT, "2026-12-23 10:00", "closed", None),
        (NIGHT, "2026-12-23 15:00", "open", "08:00"),
        (NIGHT, "2026-12-24 03:00", "open", "08:00"),
        (NIGHT, "2026-12-26 10:00", "open", None),
        (FROM_EIGHT, "2026-12-21 03:00", "closed", None),
        (FROM_EIGHT, "2026-12-22 03:00", "open", "08:00"),
        (FROM_EIGHT, "2026-12-25 10:00", "unknown", None),  # says nothing about holidays
        (WORKDAYS, "2026-12-23 10:00", "closed", None),
        (WORKDAYS, "2026-12-23 21:00", "open", "24:00"),
        (WORKDAYS, "2026-12-24 10:00", "open", "24:00"),  # the day before a holiday
        (WORKDAYS, "2026-12-26 10:00", "open", "24:00"),
        (MIXED, "2026-12-23 15:00", "closed", None),
        (MIXED, "2026-12-22 15:00", "open", "20:00"),
        (MIXED, "2026-12-24 09:00", "open", "20:00"),
        (LAST_ENTRY, "2026-12-23 19:59", "open", "20:00"),
        (LAST_ENTRY, "2026-12-23 21:00", "closed", None),
        (BY_PHONE, "2026-12-23 23:30", "open", "24:00"),
        (BY_PHONE, "2026-12-23 03:00", "closed", None),
        (TWO_LINES, "2026-12-23 15:00", "open", "20:00"),
        (TWO_LINES, "2026-12-26 09:00", "open", "20:00"),
        ("dalle 9.00 alle 16.00", "2026-12-23 10:00", "unknown", None),  # which days?
        ("dalle 9.00 alle 16.00", "2026-12-23 18:00", "closed", None),
        ("aperto su appuntamento", "2026-12-23 10:00", "unknown", None),
        ("tutti i giorni 8.00-20.00, chiuso alle 13.00", "2026-12-23 10:00", "unknown", None),
        ("tutti i giorni 8.00-29.00", "2026-12-23 10:00", "unknown", None),
        ("", "2026-12-23 10:00", "unknown", None),
    ],
)
def test_state(text: str, when: str, state: str, until: str | None) -> None:
    moment = datetime.fromisoformat(when).replace(tzinfo=cau.ROME)
    assert cau.state_at(cau.parse_hours(text), moment) == (state, until)


def test_holidays() -> None:
    assert cau.is_holiday(date(2027, 3, 29))  # Easter Monday
    assert cau.is_holiday(date(2026, 4, 6))
    assert not cau.is_holiday(date(2026, 12, 24))


def test_places_and_distances() -> None:
    modena, bologna = cau.find_place("modena"), cau.find_place("BOLOGNA")
    assert 35 < cau.distance_km(modena, bologna) < 40
    assert cau.find_place("44.65, 10.93").latitude == 44.65
    assert cau.find_place("Forli").province == "FC"
    for text, reason in (("Castel", "ambiguousName"), ("Atlantide", "notFound")):
        with pytest.raises(ValidationError) as caught:
            cau.find_place(text)
        assert caught.value.reason == reason
    with pytest.raises(ValidationError):
        cau.find_place("10.0,10.0")


CENTRES = (
    ("Parma", [("1", "Centro CAU", "PARMA"), ("2", "Centro CAU", "FIDENZA")]),
    ("Modena", [("3", "Centro CAU", "MODENA"), ("4", "Ambulatorio AFT", "CARPI")]),
)
HOURS = {"1": "24 ore su 24", "2": "<p>dalle 9.00 alle 16.00</p>", "3": DAILY, "4": DAILY}


def listing() -> str:
    return "".join(
        f"<h4><span><i></i> Provincia di {province}</span></h4>"
        + "".join(f'<p> - <a href="/dettaglio/luogo/{i}">{n} ({t})</a></p>' for i, n, t in rows)
        for province, rows in CENTRES
    )


def detail(hours: str) -> str:
    return f"""<h2>Centro CAU</h2> <h5>(Casa di Esempio)</h5> <h5>Azienda</h5>
      <i class="fa fa-road"></i> Via di Esempio, 1  <div class="indent">
        41121   MODENA  Modena </div>
      <i class="fa fa-clock"></i> Orari <div class="indent">
        - Apertura al pubblico: {hours}<br /></div>
      <i class="fa fa-phone"></i> Telefoni <div class="indent">
        Fax: 000 000001<br />Informazioni: 000 000002<br />Informazioni: <br /></div></main>"""


def mock(rsps: responses.RequestsMock, **changed: str | int | Exception) -> None:
    rsps.add(responses.GET, cau.LIST_URL, body=listing())
    for key, hours in HOURS.items():
        answer = changed.get(f"c{key}", detail(hours))
        url = f"{cau.HOST}/dettaglio/luogo/{key}"
        if isinstance(answer, int):
            rsps.add(responses.GET, url, status=answer)
        else:
            rsps.add(responses.GET, url, body=answer)


def test_list(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps)
    data = run("cau", "list", "-p", "MO").json
    assert [(c["municipality"], c["type"]) for c in data["centres"]] == [
        ("Modena", "cau"),
        ("Carpi", "aft"),
    ]
    first = data["centres"][0]
    assert first["state"] == "open"
    assert first["acceptsUntil"] == "20:00"
    assert first["address"] == "Via di Esempio, 1, 41121"
    assert first["site"] == "Casa di Esempio"
    assert first["phones"] == ["Informazioni: 000 000002"]
    assert first["hours"] == "Tutti i giorni dalle ore 08.00 alle 20.00."
    assert first["distanceKm"] is None
    assert "112" in data["notice"]
    assert len(rsps.calls) == 3  # only the pages of that province


def test_nearest_open(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps)
    data = run("cau", "list", "--near", "Fidenza").json
    assert [c["municipality"] for c in data["centres"]] == ["Fidenza", "Parma", "Carpi", "Modena"]
    assert data["centres"][0]["state"] == "unknown"
    data = run("cau", "list", "--near", "Fidenza", "--open", "--limit", "1").json
    assert [c["municipality"] for c in data["centres"]] == ["Parma"]
    assert all("Fidenza" not in str(c.request.url) for c in rsps.calls)


def test_table(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps, c4=500)
    result = run("-f", "table", "cau", "list", "-p", "MO")
    assert "Tutti i giorni" in result.out
    assert "warning: Carpi" in result.err


def test_partial_and_total_failures(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps, c3=requests.ConnectionError("down"), c4="<html>changed</html>")
    data = run("cau", "list", "--name", "r").json
    assert {f["municipality"] for f in data["failed"]} == {"Carpi"}
    assert data["centres"][-1]["state"] == "unknown"
    assert run("cau", "list", "-p", "MO").code == 1


def test_changed_list_is_an_error(rsps: responses.RequestsMock, run: Run) -> None:
    rsps.add(responses.GET, cau.LIST_URL, body="<html></html>")
    assert run("cau", "list").error["reason"] == "unexpectedFormat"
    rsps.replace(responses.GET, cau.LIST_URL, body=listing().replace("Parma<", "Atlantide<"))
    assert run("cau", "list").error["reason"] == "unexpectedFormat"
    rsps.replace(responses.GET, cau.LIST_URL, status=503)
    assert run("cau", "list").code == 1


def test_when_to_choose_a_cau(run: Run) -> None:
    data = run("cau", "when").json
    assert (
        "dolore al petto" in data["call112For"] and "febbre e sintomi influenzali" in data["cauFor"]
    )
    assert not set(data["call112For"]) & set(data["cauFor"])
    assert "112" in data["advice"] and all(u.startswith("https://") for u in data["source"]["urls"])
    table = run("-f", "table", "cau", "when")
    assert table.out.index("dolore al petto") < table.out.index("febbre")
    assert "not a triage" in table.err


def test_wrong_input(run: Run) -> None:
    assert run("cau", "list", "-p", "MI").code == 3
    assert run("cau", "list", "--near", "Atlantide").code == 3
