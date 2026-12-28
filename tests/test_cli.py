"""End-to-end tests of the commands, with CUPWeb and the browser mocked."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import responses

from sanita_er_cli import __version__, cdp
from sanita_er_cli import config as cfg
from sanita_er_cli.session import SessionStore
from sanita_er_cli.slots import BOOKING_URL

from .conftest import (
    BASE,
    NRE,
    SECRET_COOKIE,
    SELF_CF,
    WIZARD,
    Clock,
    Result,
    acting_page,
    fake_token,
    fixture_text,
    mock_anonymous,
    mock_page,
    mock_slots,
    mock_wizard,
)

Run = Callable[..., Result]


# ------------------------------------------------------------------------ basics


def test_version_and_help(run: Run) -> None:
    assert run("--version").out.strip() == f"sanita-er, version {__version__}"
    result = run("--help")
    assert result.code == 0
    for word in ("auth", "slots", "watch", "info", "doctor", "schema"):
        assert word in result.out


def test_usage_errors_are_json_exit_3(run: Run) -> None:
    result = run("slots")
    assert result.code == 3 and result.error["reason"] == "invalidArgument"
    assert run("nope").code == 3


def test_invalid_format_and_config(run: Run, env: dict[str, str]) -> None:
    assert run("-f", "xml", "info", "channels").code == 3
    path = cfg.config_path(env)
    path.parent.mkdir(parents=True)
    path.write_text("[defaults\n")
    assert run("info", "channels").code == 3
    path.write_text('[watch]\nnotify = "email"\n')
    assert run("info", "channels").error["message"].startswith("Invalid notify mode")


def test_schema_lists_every_command(run: Run) -> None:
    schema = run("schema").json
    names = {c["command"] for c in schema["commands"]}
    assert {
        "sanita-er slots",
        "sanita-er watch",
        "sanita-er auth login",
        "sanita-er info deadline",
        "sanita-er bookings list",
        "sanita-er waitlists list",
    } <= names
    assert schema["exitCodes"]["no_match"] == 6
    one = run("schema", "slots").json
    assert {p["name"] for p in one["params"]} >= {"nre", "provinces", "within_target", "save_html"}
    assert run("schema", "nothing").code == 3


def test_internal_errors_are_exit_5(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("kaput")

    monkeypatch.setattr("sanita_er_cli.commands.info.knowledge.PRIORITIES", None)
    monkeypatch.setattr("sanita_er_cli.commands.info.views.PRIORITIES", boom)
    result = run("info", "priorities")
    assert result.code == 5 and result.error["reason"] == "internal"
    assert "Traceback" not in result.err
    assert "Traceback" in run("--debug", "info", "priorities").err


def test_table_output_and_fields(run: Run) -> None:
    table = run("-f", "table", "info", "channels").out
    assert "CHANNEL" in table and "800 033 033" in table
    only = run("--fields", "name", "info", "channels").json
    assert only["channels"][0] == {"name": "Regional toll-free number (CUP)"}


# ------------------------------------------------------------------------ info


def test_info_commands(run: Run) -> None:
    priorities = run("info", "priorities").json
    assert [p["class"] for p in priorities["priorities"]] == ["U", "B", "D", "P"]
    assert "not legal" in priorities["disclaimer"]
    rights = run("info", "rights").json
    assert rights["sources"] and any("tutela" in line for line in rights["summary"])
    assert run("info", "channels").json["channels"][1]["contact"] == "agendeaperte@auslromagna.it"


def test_info_deadline(run: Run) -> None:
    assert run("info", "deadline", "D", "--kind", "visit").json["deadline"] == "2026-12-02"
    assert (
        run("info", "deadline", "d", "--kind", "instrumental", "--from", "2026-11-10").json[
            "deadline"
        ]
        == "2027-01-09"
    )
    assert run("info", "deadline", "B").json["maxDays"] == 10
    assert run("info", "deadline", "D").code == 3
    assert run("info", "deadline", "U").code == 3
    assert run("info", "deadline", "X").code == 3


# ------------------------------------------------------------------------ config


def test_config_show_and_init(run: Run, env: dict[str, str]) -> None:
    shown = run("config", "show").json
    assert shown["configFileExists"] is False
    assert shown["watch"] == {"interval": "10m", "notify": "auto"}
    written = run("config", "init").json["written"]
    assert Path(written).read_text().startswith("# sanita-er-cli configuration")
    assert run("config", "init").code == 3
    assert run("config", "init", "--force").code == 0


def test_config_defaults_and_environment(
    run: Run, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = cfg.config_path(env)
    path.parent.mkdir(parents=True)
    path.write_text('[defaults]\nprovinces = ["mo"]\n[watch]\ninterval = "20m"\n')
    shown = run("config", "show").json
    assert shown["defaults"]["provinces"] == ["MO"]
    assert shown["watch"]["interval"] == "20m"
    monkeypatch.setenv("SANITA_ER_PROVINCES", "re, pr")
    monkeypatch.setenv("SANITA_ER_NOTIFY", "none")
    shown = run("config", "show").json
    assert shown["defaults"]["provinces"] == ["RE", "PR"]
    assert shown["watch"]["notify"] == "none"


# ------------------------------------------------------------------------ auth


def test_auth_status(run: Run, rsps: responses.RequestsMock, signed_in: SessionStore) -> None:
    mock_page(rsps, "listaprenotazioni.htm", fixture_text("bookings.html"))
    status = run("auth", "status").json
    assert status["fse"]["saved"] is False
    status = status["cupweb"]
    assert status["loggedIn"] is True and status["cookies"] == ["JSESSIONID"]
    offline = run("auth", "status", "--offline").json["cupweb"]
    assert offline["loggedIn"] is None
    assert SECRET_COOKIE not in run("auth", "status").out


def test_auth_status_when_expired_or_missing(
    run: Run, rsps: responses.RequestsMock, store: SessionStore, clock: Clock
) -> None:
    missing = run("auth", "status").json
    assert missing["cupweb"]["saved"] is False and missing["fse"]["loggedIn"] is None
    store.new([{"name": "JSESSIONID", "value": "x" * 20, "domain": "www.cupweb.it"}], clock.now())
    mock_anonymous(rsps)
    status = run("auth", "status").json["cupweb"]
    assert status["loggedIn"] is False and "expired" in status["hint"]


def test_auth_import(
    run: Run, rsps: responses.RequestsMock, store: SessionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SANITA_ER_JSESSIONID", SECRET_COOKIE)
    mock_page(rsps, "listaprenotazioni.htm", fixture_text("bookings.html"))
    result = run("auth", "import")
    assert result.code == 0 and result.json["profile"] == "unknown"
    assert SECRET_COOKIE not in result.out + result.err
    assert store.require().cookies[0]["value"] == SECRET_COOKIE


def test_auth_import_rejects_bad_or_expired_values(
    run: Run, rsps: responses.RequestsMock, store: SessionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SANITA_ER_JSESSIONID", "short")
    assert run("auth", "import").error["reason"] == "invalidCookie"
    monkeypatch.setenv("SANITA_ER_JSESSIONID", SECRET_COOKIE)
    mock_anonymous(rsps)
    result = run("auth", "import")
    assert result.code == 2 and result.error["reason"] == "loginRequired"
    assert store.load() is None


def test_auth_import_reads_stdin(
    run: Run,
    rsps: responses.RequestsMock,
    store: SessionStore,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    stdin = tmp_path / "in.txt"
    stdin.write_text(SECRET_COOKIE + "\n")
    monkeypatch.setattr(sys, "stdin", stdin.open())
    mock_page(rsps, "listaprenotazioni.htm", fixture_text("bookings.html"))
    assert run("auth", "import").code == 0


def test_auth_logout(run: Run, rsps: responses.RequestsMock, signed_in: SessionStore) -> None:
    rsps.add(responses.GET, f"{BASE}/logout.htm", body="bye")
    result = run("auth", "logout", "--remote").json
    assert result == {"removedLocalSession": True, "endedRemoteSession": True}
    assert signed_in.load() is None
    assert run("auth", "logout").json == {"removedLocalSession": False, "endedRemoteSession": False}


class FakeBrowser:
    """Replaces the DevTools helpers: a browser that is, at some point, signed in."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, alive: bool = True) -> None:
        self.is_alive = alive
        self.urls: list[str] = ["https://idp.example/spid"]
        self.cookies: list[dict[str, Any]] = []
        self.launched: list[tuple[Any, ...]] = []
        self.closed = False
        monkeypatch.setattr(cdp, "alive", lambda _url: self.is_alive)
        monkeypatch.setattr(cdp, "tab_urls", lambda _url: list(self.urls))
        monkeypatch.setattr(cdp, "cupweb_cookies", lambda _url, connector=None: list(self.cookies))
        monkeypatch.setattr(cdp, "close_browser", lambda _url, connector=None: self.close())
        self.tokens: dict[str, Any] | None = None
        self.opened: list[str] = []
        monkeypatch.setattr(cdp, "fse_tokens", lambda _url, connector=None: self.tokens)
        monkeypatch.setattr(cdp, "open_tab", lambda _url, page: self.opened.append(page))
        monkeypatch.setattr(cdp, "find_chrome", lambda _env=None: "/bin/chrome")
        monkeypatch.setattr(cdp, "launch", self.launch)

    def launch(self, *args: Any) -> None:
        self.launched.append(args)
        self.is_alive = True

    def close(self) -> None:
        self.closed = True

    def sign_in(self) -> None:
        self.urls = ["https://www.cupweb.it/cup_web_regionale/prenotazione.htm"]
        self.cookies = [
            {"name": "JSESSIONID", "value": SECRET_COOKIE, "domain": "www.cupweb.it", "path": "/"}
        ]


def test_auth_login_saves_the_session_and_closes_the_browser(
    run: Run, rsps: responses.RequestsMock, store: SessionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = FakeBrowser(monkeypatch, alive=False)
    browser.sign_in()
    mock_page(rsps, "listaprenotazioni.htm", fixture_text("bookings.html"))
    result = run("auth", "login", "--only", "cupweb")
    assert result.code == 0, result.err
    assert result.json["loggedIn"] is True and result.json["browserClosed"] is True
    assert browser.closed and len(browser.launched) == 1
    assert browser.launched[0][3].endswith("startCWR.htm?contratto=SSN")
    assert store.require().profile == "self"
    assert SECRET_COOKIE not in result.out + result.err


def test_auth_login_signs_in_to_both_with_one_browser(
    run: Run, rsps: responses.RequestsMock, store: SessionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = FakeBrowser(monkeypatch, alive=False)
    browser.sign_in()
    access, refresh = fake_token(600, "a"), fake_token(3600, "r")
    browser.tokens = {"access": access, "refresh": refresh, "cf": SELF_CF, "device": "d"}
    mock_page(rsps, "listaprenotazioni.htm", fixture_text("bookings.html"))
    result = run("auth", "login")
    assert result.code == 0, result.err
    assert result.json["services"] == ["fse", "cupweb"]
    assert result.json["fseUntil"] == "2026-11-02T11:00:00+01:00"
    assert len(browser.launched) == 1 and browser.launched[0][3].endswith("/fse20/")
    assert browser.opened == ["https://www.cupweb.it/cup_web_regionale/startCWR.htm?contratto=SSN"]
    assert browser.closed
    assert access not in result.out + result.err and refresh not in result.out + result.err
    assert store.require().profile == "self"


def test_auth_login_ignores_the_expired_tokens_of_an_old_tab(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = FakeBrowser(monkeypatch)
    old = fake_token(-10)
    browser.tokens = {"access": old, "refresh": old, "cf": SELF_CF}
    result = run("auth", "login", "--only", "fse", "--timeout", "10s")
    assert result.error["reason"] == "loginTimeout"


def test_auth_login_waits_until_the_probe_succeeds(
    run: Run,
    rsps: responses.RequestsMock,
    store: SessionStore,
    monkeypatch: pytest.MonkeyPatch,
    clock: Clock,
) -> None:
    browser = FakeBrowser(monkeypatch)
    browser.sign_in()
    # first reading: still the anonymous session; the second one (page changed) is valid
    mock_anonymous(rsps)
    mock_page(rsps, "listaprenotazioni.htm", fixture_text("bookings.html"))
    original_sleep = clock.sleep

    def sleeping(seconds: float) -> None:
        original_sleep(seconds)
        browser.urls = ["https://www.cupweb.it/cup_web_regionale/main.htm"]

    monkeypatch.setattr("sanita_er_cli.cli.time.sleep", sleeping)
    result = run("auth", "login", "--only", "cupweb", "--keep-browser")
    assert result.code == 0 and result.json["browserClosed"] is False
    assert not browser.closed and not browser.launched
    assert clock.slept  # it waited at least once


def test_auth_login_times_out(
    run: Run, rsps: responses.RequestsMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = FakeBrowser(monkeypatch)
    browser.urls = ["https://idp.example/spid"]
    result = run("auth", "login", "--only", "cupweb", "--timeout", "10s")
    assert result.code == 2 and result.error["reason"] == "loginTimeout"
    assert not browser.closed


def test_auth_login_preconditions(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    browser = FakeBrowser(monkeypatch, alive=False)
    assert run("auth", "login", "--no-launch").error["reason"] == "browserUnreachable"
    monkeypatch.setattr(cdp, "find_chrome", lambda _env=None: None)
    assert run("auth", "login").error["reason"] == "chromeNotFound"
    assert run("auth", "login", "--cdp", "http://192.168.1.2:9222").error["reason"] == "notLoopback"
    assert run("auth", "login", "--timeout", "soon").code == 3
    assert not browser.launched


def test_auth_login_chrome_that_never_answers(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    browser = FakeBrowser(monkeypatch, alive=False)
    monkeypatch.setattr(browser, "launch", lambda *_a: None)
    monkeypatch.setattr(cdp, "launch", browser.launch)
    assert run("auth", "login").error["reason"] == "chromeNotReady"


# ------------------------------------------------------------------------ slots


def test_slots_json(run: Run, rsps: responses.RequestsMock, signed_in: SessionStore) -> None:
    mock_slots(rsps)
    result = run("slots", NRE.lower(), "--province", "mo")
    assert result.code == 0, result.err
    data = result.json
    assert data["state"] == "open" and data["bookableOnline"] is True
    assert (data["total"], data["count"]) == (13, 2)
    assert [s["facility"] for s in data["slots"]] == [
        "OSPEDALE BETA POLIAMBULATORI",
        "CASA DI CURA GAMMA",
    ]
    first = data["slots"][0]
    assert first["date"] == "2026-11-06" and first["daysFromToday"] == 4
    assert first["municipality"] == "Modena" and first["province"] == "MO"
    assert data["recipe"]["priority"]["class"] == "D"
    assert data["actingAs"] == "self" and data["source"] == "cupweb.it"
    assert data["filters"]["provinces"] == ["MO"]
    assert data["bookingUrl"] == BOOKING_URL and BOOKING_URL in result.err
    body = rsps.calls[-1].request.body
    assert f"hid0={NRE}" in body


def test_slots_do_not_show_sensitive_details_unless_asked(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    mock_slots(rsps)
    default = run("slots", NRE, "-p", "MO")
    for secret in ("MEDICO", "quesito", "XXX"):
        assert secret not in default.out
    mock_slots(rsps)
    full = run("slots", NRE, "-p", "MO", "--full").json["recipe"]
    assert full["doctor"] == "MEDICO DI ESEMPIO"
    assert full["diagnosticQuestion"] == "quesito diagnostico di esempio"
    assert full["exemption"] == "XXX"


def test_slots_filters_sort_limit_and_table(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    mock_slots(rsps)
    by_name = run("slots", NRE, "-m", "parma", "--sort", "facility", "-n", "2").json
    assert by_name["count"] == 5 and len(by_name["slots"]) == 2 and by_name["truncated"] is True
    facilities = [s["facility"] for s in by_name["slots"]]
    assert facilities == sorted(facilities)
    mock_slots(rsps)
    none = run("slots", NRE, "--facility", "does not exist").json
    assert none["count"] == 0 and none["total"] == 13
    mock_slots(rsps)
    assert run("slots", NRE, "--before", "2026-11-06", "-p", "RE", "-p", "MO").json["count"] == 3
    mock_slots(rsps)
    table = run("-f", "table", "slots", NRE, "-p", "MO")
    assert "OSPEDALE BETA POLIAMBULATORI" in table.out and "Castelfranco" in table.out


def test_slots_defaults_to_the_configured_provinces(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore, env: dict[str, str]
) -> None:
    path = cfg.config_path(env)
    path.parent.mkdir(parents=True)
    path.write_text('[defaults]\nprovinces = ["MO"]\n')
    mock_slots(rsps)
    assert run("slots", NRE).json["count"] == 2


def test_slots_within_target(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    mock_slots(rsps)
    ambiguous = run("slots", NRE, "--within-target")
    assert ambiguous.code == 3 and ambiguous.error["reason"] == "ambiguousTarget"
    mock_slots(rsps)
    data = run("slots", NRE, "--within-target", "--kind", "visit").json
    assert data["targetDays"] == 30 and data["count"] == 4
    assert all(s["withinTarget"] for s in data["slots"])


def test_slots_closed_online(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    mock_slots(rsps, "slots_closed.html")
    result = run("slots", NRE, "-p", "MO")
    assert result.code == 0
    data = result.json
    assert data["state"] == "closed" and data["bookableOnline"] is False
    assert "bookingUrl" not in data
    assert data["slots"] == [] and "800 033 033" in data["hint"]
    assert {c["contact"] for c in data["channels"]} >= {
        "800 033 033",
        "agendeaperte@auslromagna.it",
    }
    assert "Not bookable online" in result.err


def test_slots_unrecognised_page(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    mock_slots(rsps, "slots_unknown.html")
    data = run("slots", NRE).json
    assert data["state"] == "unknown" and "--save-html" in data["hint"]


def test_slots_save_html(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore, tmp_path: Path
) -> None:
    mock_slots(rsps)
    target = tmp_path / "page.html"
    result = run("slots", NRE, "--save-html", str(target))
    assert "Passo" in target.read_text() and "personal data" in result.err


def test_slots_need_a_login_and_a_valid_nre(
    run: Run, rsps: responses.RequestsMock, store: SessionStore, signed_in: SessionStore
) -> None:
    assert run("slots", "123").error["reason"] == "invalidNre"
    mock_anonymous(rsps, "prenotazione.htm")
    result = run("slots", NRE)
    assert result.code == 2 and result.error["reason"] == "loginRequired"


def test_slots_without_any_session(run: Run) -> None:
    result = run("slots", NRE)
    assert result.code == 2 and "auth login" in result.error["hint"]


def test_slots_as_a_delegation(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    own, acting = fixture_text("switch_links.html"), acting_page("Persona Due")
    recipes = fixture_text("recipes_list.html").replace("<body>", "<body>" + acting)
    for page in (own, acting, acting, own):
        mock_page(rsps, "prenotazione.htm", page)
    mock_page(rsps, "switchuser.htm", "ok")
    mock_page(rsps, "prenotazioneSpecialistica.htm", recipes)
    mock_page(rsps, "prenotazioneSpecialistica.htm", fixture_text("recipes_list.html"))
    rsps.add(responses.POST, WIZARD, body=fixture_text("slots_step2.html"))
    assert run("slots", NRE, "--as", "due", "-p", "MO").json["actingAs"] == "Persona Due"
    assert signed_in.require().profile == "Persona Due"
    # without --as the answer is about yourself again
    assert run("slots", NRE, "-p", "MO").json["actingAs"] == "self"
    # a number would mean different people on the two services; an ambiguous name is refused
    assert run("slots", NRE, "--as", "1").error["reason"] == "personByNumber"
    assert run("slots", NRE, "--as", "persona").error["reason"] == "unknownPerson"


def test_slots_empty_is_asked_twice(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    mock_wizard(rsps)
    empty = "<html><body>Passo 2 / 4 <p>Nessuna disponibilit\u00e0</p></body></html>"
    rsps.add(responses.POST, WIZARD, body=empty)
    rsps.add(responses.POST, WIZARD, body=fixture_text("slots_step2.html"))
    assert run("slots", NRE).json["total"] == 13


def test_a_session_secret_never_appears_in_output(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    mock_wizard(rsps)
    rsps.add(responses.POST, WIZARD, status=500)
    result = run("--debug", "slots", NRE)
    assert result.code == 1
    assert SECRET_COOKIE not in result.out + result.err
    assert "jsessionid" not in (result.out + result.err).lower()


# ------------------------------------------------------------------------ watch


def test_watch_stops_when_a_slot_in_the_area_appears(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore, clock: Clock, tmp_path: Path
) -> None:
    mock_slots(rsps, "slots_closed.html")
    mock_slots(rsps, "slots_step2.html")
    log = tmp_path / "watch.jsonl"
    hook_out = tmp_path / "hook.json"
    hook = (
        f"{sys.executable} -c \"import sys; open({str(hook_out)!r}, 'w').write(sys.stdin.read())\""
    )
    result = run(
        "watch",
        NRE,
        "-p",
        "MO",
        "--every",
        "10m",
        "--notify",
        "none",
        "--exec",
        hook,
        "--log",
        str(log),
    )
    assert result.code == 0, result.err
    events = result.lines
    assert [e["event"] for e in events] == ["start", "poll", "poll", "match"]
    assert events[1]["state"] == "closed" and events[2]["matches"] == 2
    assert events[-1]["slots"][0]["facility"] == "OSPEDALE BETA POLIAMBULATORI"
    assert events[-1]["bookingUrl"] == BOOKING_URL
    assert 510 <= clock.slept[0] <= 690  # 10 minutes, give or take the jitter
    assert [json.loads(line)["event"] for line in log.read_text().splitlines()] == [
        "start",
        "poll",
        "poll",
        "match",
    ]
    assert json.loads(hook_out.read_text())["count"] == 2
    assert signed_in.require().validated_at != signed_in.require().saved_at


def test_watch_survives_another_command_switching_person(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    own = fixture_text("switch_links.html")
    for page in (own, own, acting_page("Persona Due"), own):
        mock_page(rsps, "prenotazione.htm", page)
    mock_page(rsps, "switchuser.htm", "ok")
    mock_page(rsps, "prenotazioneSpecialistica.htm", fixture_text("recipes_list.html"))
    rsps.add(responses.POST, WIZARD, body=fixture_text("slots_closed.html"))
    rsps.add(responses.POST, WIZARD, body=fixture_text("slots_step2.html"))
    result = run("watch", NRE, "-p", "MO", "--notify", "none")
    assert result.code == 0, result.err
    assert any(c.request.url == f"{BASE}/switchuser.htm" for c in rsps.calls)


def test_watch_without_a_match_exits_6(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    mock_slots(rsps, "slots_closed.html")
    result = run("watch", NRE, "-p", "MO", "--every", "5m", "--for", "20m", "--notify", "none")
    assert result.code == 6 and result.error["reason"] == "noMatch"
    assert result.lines[-1]["event"] == "end"


def test_watch_change_mode_ends_ok_after_a_match(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    mock_slots(rsps, "slots_step2.html")
    result = run(
        "watch", NRE, "-p", "MO", "--mode", "change", "--max-polls", "2", "--notify", "none"
    )
    assert result.code == 0
    names = [e["event"] for e in result.lines]
    assert names.count("match") == 1 and names[-1] == "end"


def test_watch_refuses_an_interval_that_is_too_short(run: Run, signed_in: SessionStore) -> None:
    result = run("watch", NRE, "--every", "2m")
    assert result.code == 4 and result.error["reason"] == "intervalTooShort"
    assert run("watch", NRE, "--every", "soon").code == 3
    assert run("watch", NRE, "--exec", "").code == 3


def test_watch_stops_with_exit_2_when_the_session_expires(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    mock_slots(rsps, "slots_closed.html")
    mock_anonymous(rsps, "prenotazioneSpecialistica.htm", responses.POST)
    result = run("watch", NRE, "-p", "MO", "--notify", "none")
    assert result.code == 2 and result.error["reason"] == "loginRequired"
    assert [e["event"] for e in result.lines][-1] == "stopped"


def test_watch_table_output_is_human(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    mock_slots(rsps, "slots_step2.html")
    result = run("-f", "table", "watch", NRE, "-p", "MO", "--notify", "none")
    assert "MATCH: 2 slot(s)" in result.out and "{" not in result.out


# ------------------------------------------------------------------------ doctor


def test_doctor_offline(run: Run) -> None:
    result = run("doctor", "--offline")
    names = [c["check"] for c in result.json["checks"]]
    assert names == [
        "local: websocket-client",
        "local: Chrome",
        "local: CUPWeb session",
        "local: FSE session",
    ]


def test_doctor_online(run: Run, rsps: responses.RequestsMock, signed_in: SessionStore) -> None:
    mock_page(rsps, "main.htm", fixture_text("home_anonymous.html"))
    mock_anonymous(rsps)
    mock_page(rsps, "listaprenotazioni.htm", fixture_text("bookings.html"))
    rsps.add(responses.GET, "https://www.fascicolo-sanitario.it/fse20/", body="<app-root>")
    result = run("doctor")
    assert result.json["ok"] is True
    checks = {c["check"]: c for c in result.json["checks"]}
    assert checks["cupweb: home page"]["ok"] and checks["cupweb: sign-in link"]["ok"]
    assert checks["cupweb: login redirect"]["ok"]


def test_doctor_reports_a_site_that_changed(
    run: Run, rsps: responses.RequestsMock, signed_in: SessionStore
) -> None:
    mock_page(rsps, "main.htm", "<html>redesigned</html>")
    mock_page(rsps, "listaprenotazioni.htm", "<html>no redirect any more</html>")
    result = run("doctor")
    data = result.json
    assert data["ok"] is False
    failed = {c["check"] for c in data["checks"] if not c["ok"]}
    assert {"fse: web app", "cupweb: sign-in link", "cupweb: login redirect"} <= failed
