"""Browser discovery, launch and cookie capture (the WebSocket is faked)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import requests
import responses

from sanita_er_cli import cdp
from sanita_er_cli.errors import NetworkError, SetupError, UpstreamError, ValidationError

ENDPOINT = "http://127.0.0.1:9222"
WS = "ws://127.0.0.1:9222/devtools/browser/abc"


class FakeSocket:
    def __init__(self, replies: dict[str, dict[str, Any]], drop_on_recv: bool = False) -> None:
        self.replies = replies
        self.sent: list[dict[str, Any]] = []
        self.queue: list[str] = []
        self.closed = False
        self.drop_on_recv = drop_on_recv

    def send(self, payload: str) -> None:
        message = json.loads(payload)
        self.sent.append(message)
        self.queue.append(json.dumps({"id": message["id"], **self.replies[message["method"]]}))

    def recv(self) -> str:
        if self.drop_on_recv:
            raise ConnectionResetError("closing")
        return self.queue.pop(0)

    def close(self) -> None:
        self.closed = True


def version(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{ENDPOINT}/json/version", json={"webSocketDebuggerUrl": WS})


def cookie(name: str, domain: str, value: str = "v") -> dict[str, Any]:
    return {"name": name, "value": value, "domain": domain, "path": "/", "httpOnly": True}


def test_find_chrome(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert cdp.find_chrome({"SANITA_ER_CHROME": "/opt/chrome"}) == "/opt/chrome"
    monkeypatch.setattr(
        cdp.shutil, "which", lambda name: "/usr/bin/chromium" if name == "chromium" else None
    )
    assert cdp.find_chrome({}) == "/usr/bin/chromium"
    monkeypatch.setattr(cdp.shutil, "which", lambda _name: None)
    monkeypatch.setattr(cdp, "CHROME_PATHS", (str(tmp_path / "nope"),))
    assert cdp.find_chrome({}) is None
    fake = tmp_path / "chrome"
    fake.write_text("")
    monkeypatch.setattr(cdp, "CHROME_PATHS", (str(fake),))
    assert cdp.find_chrome({}) == str(fake)


def test_launch_uses_its_own_profile_and_a_loopback_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, Any] = {}

    def popen(args: list[str], **kwargs: Any) -> None:
        captured.update(args=args, kwargs=kwargs)

    monkeypatch.setattr(cdp.subprocess, "Popen", popen)
    cdp.launch("/bin/chrome", 9333, tmp_path / "profile", "https://www.cupweb.it/x")
    args = captured["args"]
    assert args[0] == "/bin/chrome"
    assert "--remote-debugging-port=9333" in args
    assert "--remote-debugging-address=127.0.0.1" in args
    assert f"--user-data-dir={tmp_path / 'profile'}" in args
    assert args[-1] == "https://www.cupweb.it/x"
    assert (tmp_path / "profile").is_dir()


def test_launch_failure_is_a_setup_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise FileNotFoundError("no such file")

    monkeypatch.setattr(cdp.subprocess, "Popen", boom)
    with pytest.raises(SetupError) as err:
        cdp.launch("/nope", 9222, tmp_path / "p", "https://www.cupweb.it/")
    assert err.value.reason == "chromeNotStarted"


def test_alive_and_tabs(rsps: responses.RequestsMock) -> None:
    version(rsps)
    rsps.add(
        responses.GET,
        f"{ENDPOINT}/json/list",
        json=[
            {"type": "page", "url": "https://idp.example/login"},
            {"type": "service_worker", "url": "https://www.cupweb.it/sw.js"},
        ],
    )
    assert cdp.alive(ENDPOINT)
    assert cdp.tab_urls(ENDPOINT) == ["https://idp.example/login"]
    assert not cdp.on_cupweb(ENDPOINT)
    rsps.replace(
        responses.GET,
        f"{ENDPOINT}/json/list",
        json=[{"type": "page", "url": "https://www.cupweb.it/cup_web_regionale/main.htm"}],
    )
    assert cdp.on_cupweb(ENDPOINT)


def test_unreachable_browser(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{ENDPOINT}/json/version", body=requests.ConnectionError("refused"))
    assert not cdp.alive(ENDPOINT)
    with pytest.raises(NetworkError) as err:
        cdp.tab_urls(ENDPOINT)
    assert err.value.reason == "browserUnreachable"


def test_only_loopback_endpoints_are_used() -> None:
    with pytest.raises(ValidationError):
        cdp.alive("http://192.168.0.9:9222")
    with pytest.raises(ValidationError):
        cdp.tab_urls("http://192.168.0.9:9222")


def test_cookies_are_filtered_to_cupweb(rsps: responses.RequestsMock) -> None:
    version(rsps)
    sock = FakeSocket(
        {
            "Storage.getCookies": {
                "result": {
                    "cookies": [
                        cookie("JSESSIONID", "www.cupweb.it", "secret"),
                        cookie("ROUTEID", ".cupweb.it"),
                        cookie("tracker", ".example.com"),
                        cookie("other", "notcupweb.it"),
                    ]
                }
            }
        }
    )
    cookies = cdp.cupweb_cookies(ENDPOINT, lambda url: sock if url == WS else FakeSocket({}))
    assert [c["name"] for c in cookies] == ["JSESSIONID", "ROUTEID"]
    assert sock.closed and sock.sent[0]["method"] == "Storage.getCookies"
    assert set(cookies[0]) == {"name", "value", "domain", "path"}


def test_cookie_capture_falls_back_to_the_network_domain(rsps: responses.RequestsMock) -> None:
    version(rsps)
    sock = FakeSocket(
        {
            "Storage.getCookies": {"error": {"message": "not supported"}},
            "Network.getAllCookies": {
                "result": {"cookies": [cookie("JSESSIONID", "www.cupweb.it")]}
            },
        }
    )
    cookies = cdp.cupweb_cookies(ENDPOINT, lambda _url: sock)
    assert [c["name"] for c in cookies] == ["JSESSIONID"]
    assert [m["method"] for m in sock.sent] == ["Storage.getCookies", "Network.getAllCookies"]


def test_both_methods_failing_is_an_upstream_error(rsps: responses.RequestsMock) -> None:
    version(rsps)
    failing = {"error": {"message": "no"}}
    sock = FakeSocket({"Storage.getCookies": failing, "Network.getAllCookies": failing})
    with pytest.raises(UpstreamError) as err:
        cdp.cupweb_cookies(ENDPOINT, lambda _url: sock)
    assert err.value.reason == "cdpError"
    assert sock.closed


def test_a_websocket_url_outside_loopback_is_refused(rsps: responses.RequestsMock) -> None:
    rsps.add(
        responses.GET,
        f"{ENDPOINT}/json/version",
        json={"webSocketDebuggerUrl": "ws://evil.example/devtools/browser/abc"},
    )
    with pytest.raises(ValidationError):
        cdp.cupweb_cookies(ENDPOINT, lambda _url: FakeSocket({}))


def test_close_browser_tolerates_the_dropped_socket(rsps: responses.RequestsMock) -> None:
    version(rsps)
    sock = FakeSocket({"Browser.close": {"result": {}}}, drop_on_recv=True)
    cdp.close_browser(ENDPOINT, lambda _url: sock)
    assert sock.closed and sock.sent[0]["method"] == "Browser.close"


def test_fse_tokens_are_read_only_from_the_fse_tab(rsps: responses.RequestsMock) -> None:
    page_ws = "ws://127.0.0.1:9222/devtools/page/1"
    tabs = [
        {"type": "page", "url": "https://evil.example/fse20/", "webSocketDebuggerUrl": page_ws},
        {
            "type": "page",
            "url": "https://www.fascicolo-sanitario.it/fse20/it/home",
            "webSocketDebuggerUrl": page_ws,
        },
    ]
    rsps.add(responses.GET, f"{ENDPOINT}/json/list", json=tabs)

    def reply(**values: Any) -> FakeSocket:
        value = {"result": {"result": {"value": json.dumps(values)}}}
        return FakeSocket({"Runtime.evaluate": value})

    signed = reply(access="a", refresh="r", cf="c")
    opened: list[str] = []

    def connect(url: str) -> FakeSocket:
        opened.append(url)
        return signed

    assert cdp.fse_tokens(ENDPOINT, connect) == {"access": "a", "refresh": "r", "cf": "c"}
    assert len(opened) == 1 and signed.closed
    waiting = reply(access=None, refresh=None, cf=None)
    assert cdp.fse_tokens(ENDPOINT, lambda _url: waiting) is None


def test_open_tab(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.PUT, f"{ENDPOINT}/json/new", json={})
    cdp.open_tab(ENDPOINT, "https://www.cupweb.it/x?a=b")
    assert rsps.calls[0].request.url.endswith("/json/new?https://www.cupweb.it/x?a=b")
    rsps.replace(responses.PUT, f"{ENDPOINT}/json/new", status=405)
    with pytest.raises(NetworkError):
        cdp.open_tab(ENDPOINT, "https://www.cupweb.it/")
