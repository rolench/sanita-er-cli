"""The live state of the emergency departments. Fixtures: real shape, invented numbers."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
import requests
import responses

from sanita_er_cli import cli, emergency
from sanita_er_cli.commands import emergency as command
from tests.conftest import Result, fixture_text

URLS = {s.key: s.url for s in emergency.SOURCES}
Run = Callable[..., Result]


@pytest.fixture(autouse=True)
def registered() -> None:
    for item in command.COMMANDS:
        cli.cli.add_command(item)


def payload(key: str) -> Any:
    return json.loads(fixture_text(f"emergency_{key}.json"))


def mock(rsps: responses.RequestsMock, **changed: Any) -> None:
    for key, url in URLS.items():
        method = responses.GET if key == "bologna" else responses.POST
        answer = changed.get(key, payload(key))
        if isinstance(answer, int):
            rsps.add(method, url, status=answer)
        elif isinstance(answer, Exception | str):
            rsps.add(method, url, body=answer)
        else:
            rsps.add(method, url, json=answer)


def named(result: Result, text: str) -> dict[str, Any]:
    return next(d for d in result.json["departments"] if text in d["name"])


def code(department: dict[str, Any], color: str) -> dict[str, Any]:
    return next(c for c in department["codes"] if c["code"] == color)


def test_list_reads_every_source(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps)
    result = run("emergency", "list")
    assert result.code == 0
    assert len(result.json["departments"]) == 14
    assert result.json["failed"] == []
    assert result.json["retrievedAt"] == "2026-11-02T10:00:00+01:00"
    assert "112" in result.json["notice"]
    assert "CAU" in result.json["coverage"]
    provinces = [d["province"] for d in result.json["departments"]]
    assert provinces == sorted(provinces)


def test_romagna_fields(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps)
    ravenna = named(run("emergency", "list", "-p", "ra"), "Ravenna")
    assert (ravenna["present"], ravenna["waiting"]) == (28, 8)
    assert ravenna["inTreatment"] is None
    assert ravenna["updatedAt"] is None
    assert ravenna["stale"] is None
    azure = code(ravenna, "azure")
    assert (azure["waiting"], azure["averageWaitMinutes"], azure["longestWaitMinutes"]) == (
        5,
        100,
        210,
    )
    red = code(ravenna, "red")
    assert (red["present"], red["waiting"], red["averageWaitMinutes"]) == (2, 0, None)
    asked = json.loads(rsps.calls[0].request.body or "")
    assert len(rsps.calls) == 1
    assert len(asked["ps_id_list"]) == 7


def test_ferrara_fields_and_old_data(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps)
    result = run("emergency", "list", "-a", "ferrara")
    cona = named(result, "Cona")
    assert (cona["waiting"], cona["inTreatment"], cona["present"]) == (11, 23, 34)
    assert cona["updatedAt"] == "2026-11-02T09:50:12+01:00"
    assert cona["stale"] is False
    assert code(cona, "azure")["averageWaitMinutes"] is None
    assert code(cona, "azure")["present"] is None
    assert named(result, "Argenta")["stale"] is False
    assert named(result, "Delta")["stale"] is True


def test_bologna_fields(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps)
    result = run("emergency", "list", "-p", "BO")
    orsola = named(result, "Orsola")
    assert (orsola["waiting"], orsola["inTreatment"], orsola["inObservation"]) == (10, 8, 1)
    assert orsola["present"] is None
    assert orsola["updatedAt"] is None
    assert [c["code"] for c in orsola["codes"]] == ["red", "orange", "azure", "green", "white"]
    assert named(result, "Bazzano")["municipality"] == "Valsamoggia"
    assert named(result, "Oculistico")["name"].count("  ") == 0


def test_an_unexpected_colour_is_shown_not_dropped(rsps: responses.RequestsMock, run: Run) -> None:
    bologna, ferrara = payload("bologna"), payload("ferrara")
    bologna["results"][0]["totals"][0]["codes"]["YELLOW"] = 2
    ferrara[0]["attesa"]["priorities"].append({"code": "N", "count": 1, "name": "Nero"})
    mock(rsps, bologna=bologna, ferrara=ferrara)
    result = run("emergency", "list")
    assert named(result, "Orsola")["waiting"] == 12
    assert code(named(result, "Orsola"), "yellow")["waiting"] == 2
    assert code(named(result, "Argenta"), "N")["name"] == "Nero"


def test_an_unknown_bologna_department_is_kept(rsps: responses.RequestsMock, run: Run) -> None:
    bologna = payload("bologna")
    bologna["results"][1]["id"] = 99
    mock(rsps, bologna=bologna)
    found = named(run("emergency", "list", "-p", "BO"), "Bazzano")
    assert (found["municipality"], found["province"]) == (None, "BO")


def test_filters_and_sorting(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps)
    by_name = run("emergency", "list", "--name", "forli")
    assert [d["municipality"] for d in by_name.json["departments"]] == ["Forlì"]
    result = run("emergency", "list", "--sort", "waiting", "-n", "3")
    counts = [d["waiting"] for d in result.json["departments"]]
    assert counts == [0, 0, 1]
    everyone = run("emergency", "list", "--sort", "waiting").json["departments"]
    assert "Oculistico" in everyone[-1]["name"]
    assert "may be closed" in everyone[-1]["note"]
    assert everyone[0]["note"] is None
    assert result.json["truncated"] is True


def test_one_source_down_is_reported(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps, romagna=503)
    result = run("emergency", "list")
    assert result.code == 0
    assert len(result.json["departments"]) == 7
    assert [(f["authority"], f["reason"]) for f in result.json["failed"]] == [
        ("romagna", "upstreamError")
    ]


@pytest.mark.parametrize("fmt", ["table", "ndjson"])
def test_failures_are_visible_in_every_format(
    rsps: responses.RequestsMock, run: Run, fmt: str
) -> None:
    mock(rsps, romagna=503)
    result = run("-f", fmt, "emergency", "list")
    assert "warning: AUSL Romagna answered HTTP 503" in result.err
    assert "112" in result.err
    assert "Cona" in result.out


def test_every_source_down_is_an_error(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps, romagna=500, ferrara=requests.ConnectionError("down"), bologna="<html>")
    result = run("emergency", "list")
    assert result.code == 1
    assert result.out == ""
    assert [f["reason"] for f in result.error["failed"]] == [
        "upstreamError",
        "networkError",
        "unexpectedFormat",
    ]


def broken(key: str, change: Callable[[Any], Any]) -> Any:
    data = payload(key)
    return change(data) or data


@pytest.mark.parametrize(
    ("key", "change"),
    [
        ("romagna", lambda d: {"items": d}),
        ("romagna", lambda d: d[0].pop("encountersStatus") and None),
        ("romagna", lambda d: d[0]["encountersStatus"].pop("openingWait") and None),
        ("romagna", lambda d: d[0].update(id="114-XX")),
        ("romagna", lambda d: d[0]["encountersStatus"]["opening"][0].update(count="9")),
        ("ferrara", lambda d: d[0].update(lastUpdate="yesterday")),
        ("ferrara", lambda d: d[0].update(id="other")),
        ("ferrara", lambda d: d[0]["attesa"].update(tot=-1)),
        ("bologna", lambda d: d.update(results=[])),
        ("bologna", lambda d: d.update(total=40)),
        ("bologna", lambda d: d["results"][0]["totals"].pop(0) and None),
        ("bologna", lambda d: d["results"][0]["totals"][0]["codes"].pop("RED") and None),
        ("bologna", lambda d: d["results"][0]["totals"][2].update(type="CALLED")),
    ],
)
def test_a_changed_format_is_an_error(
    rsps: responses.RequestsMock, run: Run, key: str, change: Callable[[Any], Any]
) -> None:
    mock(rsps, **{key: broken(key, change)})
    result = run("emergency", "list", "-a", key)
    assert result.code == 1
    assert result.error["reason"] == "unexpectedFormat"
    assert result.error["service"] == key


def test_an_empty_answer_is_an_error(rsps: responses.RequestsMock, run: Run) -> None:
    rsps.add(responses.POST, URLS["romagna"], json=[])
    assert run("emergency", "list", "-a", "romagna").error["reason"] == "unexpectedFormat"


def test_a_missing_department_is_reported(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps, romagna=payload("romagna")[1:])
    failed = run("emergency", "list", "-a", "romagna").json["failed"]
    assert [f["reason"] for f in failed] == ["missingDepartment"]
    assert "Ravenna" in failed[0]["message"]


def test_redirects_are_not_followed(rsps: responses.RequestsMock, run: Run) -> None:
    rsps.add(
        responses.GET, URLS["bologna"], status=302, headers={"Location": "https://example.org/"}
    )
    assert run("emergency", "list", "-a", "bologna").error["httpStatus"] == 302


def test_what_nobody_publishes_is_said(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps)
    cau = run("emergency", "list", "--type", "cau")
    assert (cau.code, cau.error["reason"]) == (3, "noPublicSource")
    assert "Pronto Soccorso Romagna" in cau.error["hint"]
    assert run("emergency", "list", "-p", "MO").error["reason"] == "noPublicSource"
    assert run("emergency", "list", "-p", "MI").error["reason"] == "invalidArgument"
    assert run("emergency", "list", "-p", "RN", "-a", "ferrara").code == 3
    assert len(rsps.calls) == 0
    mixed = run("emergency", "list", "-p", "RN", "-p", "MO")
    assert mixed.json["provincesWithoutSource"] == ["MO"]
    assert {d["province"] for d in mixed.json["departments"]} == {"RN"}


def test_show(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps)
    result = run("emergency", "show", "ravenna")
    assert result.json["municipality"] == "Ravenna"
    assert code(result.json, "green")["targetMinutes"] == 120
    assert result.json["source"]["name"] == "AUSL Romagna"
    table = run("-f", "table", "emergency", "show", "delta")
    assert "Verde" in table.out
    assert "OLD DATA" in table.err
    note = run("emergency", "show", "Rimini").json["source"]["note"]
    assert "ten minutes" in note and "app" in note


def test_show_needs_exactly_one_match(rsps: responses.RequestsMock, run: Run) -> None:
    mock(rsps, romagna=503)
    many = run("emergency", "show", "policlinico")
    assert (many.code, many.error["reason"]) == (3, "ambiguousName")
    none = run("emergency", "show", "rimini")
    assert none.error["reason"] == "notFound"
    assert "AUSL Romagna answered HTTP 503" in none.error["message"]


def test_only_the_known_hosts() -> None:
    assert {u.split("/")[2] for u in URLS.values()} == emergency.ALLOWED_HOSTS
