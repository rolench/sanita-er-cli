"""A dedicated Chrome for signing in, and reading the sessions from it.

The sign-in is SPID or CIE, so a person has to do it in a real browser. The CLI starts Chrome
with a profile of its own and a debugging port on the loopback interface, waits until the person
is signed in and reads the cupweb.it cookies and the FSE tokens through the Chrome DevTools
Protocol. The user's everyday Chrome profile is never touched (recent Chrome versions would ignore
the port on it).

Only loopback endpoints are accepted: a cookie jar must never be fetched from another machine.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

import requests

from sanita_er_cli import validation
from sanita_er_cli.errors import NetworkError, SetupError, UpstreamError
from sanita_er_cli.fse import LOGIN_ENTRY as FSE_APP_URL
from sanita_er_cli.http import host_allowed

DEFAULT_PORT = 9222
CHROME_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome")
CHROME_PATHS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)


class Socket(Protocol):
    def send(self, payload: str) -> object: ...
    def recv(self) -> str | bytes: ...
    def close(self) -> object: ...


Connector = Callable[[str], Socket]


def find_chrome(env: Mapping[str, str] | None = None) -> str | None:
    env = env or os.environ
    if env.get("SANITA_ER_CHROME"):
        return env["SANITA_ER_CHROME"]
    for name in CHROME_NAMES:
        found = shutil.which(name)
        if found:
            return found
    return next((p for p in CHROME_PATHS if Path(p).is_file()), None)


def launch(chrome: str, port: int, profile_dir: Path, url: str) -> None:
    """Start Chrome detached, with its own profile and a loopback debugging port."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    args = [
        chrome,
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        url,
    ]
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":  # pragma: no cover
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(args, **kwargs)  # noqa: S603
    except OSError as exc:
        raise SetupError(
            f"Cannot start Chrome: {exc}",
            hint="Set SANITA_ER_CHROME to the browser executable.",
            reason="chromeNotStarted",
        ) from exc


def _json(cdp_url: str, path: str, timeout: float = 3.0) -> Any:
    base = validation.loopback_url(cdp_url)
    try:
        response = requests.get(f"{base}{path}", timeout=timeout)  # loopback only
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as exc:
        raise NetworkError(
            f"No browser answers at {base}",
            hint="Start one with `sanita-er auth login` (it launches Chrome for you).",
            reason="browserUnreachable",
        ) from exc


def alive(cdp_url: str) -> bool:
    try:
        _json(cdp_url, "/json/version", timeout=1.0)
    except (NetworkError, UpstreamError):
        return False
    return True


def tab_urls(cdp_url: str) -> list[str]:
    return [str(t.get("url", "")) for t in _json(cdp_url, "/json/list") if t.get("type") == "page"]


def is_cupweb_url(url: str) -> bool:
    """cupweb.it and its subdomains only: ``notcupweb.it`` must not count."""
    return host_allowed(url)


def on_cupweb(cdp_url: str) -> bool:
    """True if a tab of the browser is on a cupweb.it page (so the sign-in redirect is over)."""
    return any(is_cupweb_url(u) for u in tab_urls(cdp_url))


def _default_connector(url: str) -> Socket:  # pragma: no cover - needs a real browser
    try:
        import websocket
    except ImportError as exc:
        raise SetupError(
            "Reading the session from Chrome needs the optional 'websocket-client' package",
            hint="Install the extra: pipx install 'sanita-er-cli[browser]'",
            reason="missingDependency",
        ) from exc
    # No Origin header: Chrome refuses WebSocket clients that send one it does not know.
    return websocket.create_connection(url, timeout=10, suppress_origin=True)


def _call(sock: Socket, call_id: int, method: str, params: dict[str, Any] | None = None) -> Any:
    sock.send(json.dumps({"id": call_id, "method": method, "params": params or {}}))
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        message = json.loads(sock.recv())
        if message.get("id") == call_id:
            if "error" in message:
                raise UpstreamError(
                    f"Chrome refused {method}: {message['error'].get('message')}",
                    service="chrome",
                    reason="cdpError",
                )
            return message.get("result", {})
    raise UpstreamError(f"Chrome did not answer {method}", service="chrome", reason="cdpTimeout")


def _browser_socket(cdp_url: str, connector: Connector | None) -> Socket:
    info = _json(cdp_url, "/json/version")
    ws_url = str(info.get("webSocketDebuggerUrl", ""))
    validation.loopback_url(ws_url)  # the endpoint must not redirect us elsewhere
    return (connector or _default_connector)(ws_url)


def cupweb_cookies(cdp_url: str, connector: Connector | None = None) -> list[dict[str, Any]]:
    """The cookies of cupweb.it held by the browser, as plain dicts."""
    sock = _browser_socket(cdp_url, connector)
    try:
        try:
            result = _call(sock, 1, "Storage.getCookies")
        except UpstreamError:
            result = _call(sock, 2, "Network.getAllCookies")
    finally:
        sock.close()
    return [
        {
            "name": str(c["name"]),
            "value": str(c["value"]),
            "domain": str(c["domain"]),
            "path": str(c.get("path", "/")),
        }
        for c in result.get("cookies", [])
        if is_cupweb_url(f"https://{str(c.get('domain', '')).lstrip('.')}/")
    ]


_FSE_TOKENS_JS = """(() => {
  const get = (key) =>
    sessionStorage.getItem('fse20-' + key) || localStorage.getItem('fse20-' + key);
  return JSON.stringify({access: get('access_token'), refresh: get('refresh_token'),
    cf: get('main_codiceFiscale'), device: get('device_id'), tab: get('tab_id')});
})()"""


def fse_tokens(cdp_url: str, connector: Connector | None = None) -> dict[str, Any] | None:
    """The tokens the FSE web app keeps in its own tab, once the person has signed in there."""
    for tab in _json(cdp_url, "/json/list"):
        if tab.get("type") != "page" or not str(tab.get("url", "")).startswith(FSE_APP_URL):
            continue
        ws_url = str(tab.get("webSocketDebuggerUrl", ""))
        validation.loopback_url(ws_url)
        sock = (connector or _default_connector)(ws_url)
        try:
            result = _call(
                sock, 1, "Runtime.evaluate", {"expression": _FSE_TOKENS_JS, "returnByValue": True}
            )
        finally:
            sock.close()
        try:
            tokens = json.loads(result["result"]["value"])
        except (KeyError, TypeError, ValueError):
            continue
        if tokens.get("access") and tokens.get("refresh") and tokens.get("cf"):
            return dict(tokens)
    return None


def open_tab(cdp_url: str, url: str) -> None:
    base = validation.loopback_url(cdp_url)
    try:
        requests.put(f"{base}/json/new?{quote(url, safe=':/?=&')}", timeout=5).raise_for_status()
    except requests.RequestException as exc:
        raise NetworkError(
            "Chrome did not open the page", hint=f"Open {url} by hand in that window."
        ) from exc


def close_browser(cdp_url: str, connector: Connector | None = None) -> None:
    """Ask the dedicated Chrome to quit, so its debugging port does not stay open."""
    sock = _browser_socket(cdp_url, connector)
    try:
        _call(sock, 1, "Browser.close")
    except (UpstreamError, OSError, ValueError):
        pass  # Chrome often drops the socket while closing: that is the expected outcome
    finally:
        with contextlib.suppress(OSError):
            sock.close()
