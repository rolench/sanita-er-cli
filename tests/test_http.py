"""Allowlist, visible redirects, retries and the removal of session ids from URLs."""

from __future__ import annotations

import pytest
import requests
import responses

from sanita_er_cli.errors import NetworkError, UpstreamError
from sanita_er_cli.http import BASE_URL, Http, host_allowed, strip_path_params

from .conftest import fixture_text, mock_anonymous


def test_host_allowlist() -> None:
    assert host_allowed("https://www.cupweb.it/x")
    assert host_allowed("https://cupweb.it/")
    assert not host_allowed("https://evilcupweb.it/")
    assert not host_allowed("https://cupweb.it.evil.example/")
    assert not host_allowed("https://example.org/")


def test_strip_path_params() -> None:
    assert strip_path_params(f"{BASE_URL}/main.htm;jsessionid=ABC.apicup1?a=1") == (
        f"{BASE_URL}/main.htm?a=1"
    )
    assert strip_path_params("https://www.cupweb.it/a/b.htm") == "https://www.cupweb.it/a/b.htm"


def test_redirect_chain_is_visible_and_session_ids_are_dropped(
    rsps: responses.RequestsMock,
) -> None:
    mock_anonymous(rsps)
    page = Http().get(f"{BASE_URL}/listaprenotazioni.htm")
    assert page.visited("login.htm")
    assert page.path == "main.htm"
    assert "jsessionid" not in " ".join(page.chain).lower()
    assert "jsessionid" not in page.url.lower()
    assert len(page.chain) == 3


def test_refuses_other_hosts_and_redirects_to_them(rsps: responses.RequestsMock) -> None:
    with pytest.raises(UpstreamError) as err:
        Http().get("https://example.org/")
    assert err.value.reason == "hostNotAllowed"
    rsps.add(
        responses.GET,
        f"{BASE_URL}/x.htm",
        status=302,
        headers={"Location": "https://example.org/y"},
    )
    with pytest.raises(UpstreamError) as err2:
        Http().get(f"{BASE_URL}/x.htm")
    assert err2.value.reason == "hostNotAllowed"
    assert len(rsps.calls) == 1  # the second host was never contacted


def test_redirect_loop(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE_URL}/a.htm", status=302, headers={"Location": "a.htm"})
    with pytest.raises(UpstreamError) as err:
        Http().get(f"{BASE_URL}/a.htm")
    assert err.value.reason == "redirectLoop"


def test_post_after_302_becomes_get(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE_URL}/p.htm", status=302, headers={"Location": "q.htm"})
    rsps.add(responses.GET, f"{BASE_URL}/q.htm", body="done")
    page = Http().post(f"{BASE_URL}/p.htm", {"a": "1"})
    assert page.text == "done"
    assert rsps.calls[1].request.method == "GET"


def test_retries_on_503_then_succeeds(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE_URL}/main.htm", status=503)
    rsps.add(responses.GET, f"{BASE_URL}/main.htm", body=fixture_text("home_anonymous.html"))
    assert Http().get(f"{BASE_URL}/main.htm").status == 200
    assert len(rsps.calls) == 2


def test_gives_up_with_a_clear_error(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE_URL}/main.htm", status=500)
    with pytest.raises(UpstreamError) as err:
        Http().get(f"{BASE_URL}/main.htm")
    assert err.value.http_status == 500
    rsps.replace(responses.GET, f"{BASE_URL}/main.htm", status=403)
    with pytest.raises(UpstreamError) as forbidden:
        Http(retries=0).get(f"{BASE_URL}/main.htm")
    assert forbidden.value.hint and "Do not retry" in forbidden.value.hint


def test_network_failure_is_a_network_error(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE_URL}/main.htm", body=requests.ConnectionError("down"))
    with pytest.raises(NetworkError) as err:
        Http().get(f"{BASE_URL}/main.htm")
    assert err.value.exit_code == 1


def test_cookies_round_trip(rsps: responses.RequestsMock) -> None:
    http = Http()
    http.set_cookies([{"name": "JSESSIONID", "value": "v", "domain": "www.cupweb.it", "path": "/"}])
    rsps.add(responses.GET, f"{BASE_URL}/main.htm", body="ok")
    http.get(f"{BASE_URL}/main.htm")
    assert rsps.calls[0].request.headers["Cookie"] == "JSESSIONID=v"
    assert [c["name"] for c in http.export_cookies()] == ["JSESSIONID"]
