"""``sanita-er auth``: sign in through a browser, import a cookie, check or drop the session."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from datetime import datetime
from typing import TypeVar
from urllib.parse import urlparse

import click

from sanita_er_cli import cdp, session, validation
from sanita_er_cli import config as cfg
from sanita_er_cli.commands._common import pass_app
from sanita_er_cli.context import AppContext
from sanita_er_cli.cupweb import LOGIN_ENTRY, CupWeb
from sanita_er_cli.errors import LoginRequired, SetupError
from sanita_er_cli.fse import LOGIN_ENTRY as FSE_LOGIN
from sanita_er_cli.fse import Tokens, expires_at
from sanita_er_cli.http import Http
from sanita_er_cli.output import info

_COOKIE_VALUE_RE = re.compile(r"^[A-Za-z0-9._-]{16,200}$")
POLL_SECONDS = 2.0
LABELS = {"fse": "the FSE", "cupweb": "CUPWeb"}
_SIGN_IN = "Not signed in, or expired: run `sanita-er auth login`."
T = TypeVar("T")


@click.group("auth")
def group() -> None:
    """Sign in to the FSE and CUPWeb (SPID or CIE, in a browser); manage the saved sessions."""


def _probe(app: AppContext, cookies: list[dict[str, object]]) -> bool:
    """Is a cookie jar from the browser a signed-in CUPWeb session? Uses a throwaway client."""
    http = Http(sleep=app.sleep)
    http.set_cookies(cookies)
    return CupWeb(http, app.store, app.now).check_session()


def _wait_alive(app: AppContext, endpoint: str, seconds: float = 20.0) -> None:
    waited = 0.0
    while not cdp.alive(endpoint):
        if waited >= seconds:
            raise SetupError(
                "Chrome started but its debugging port does not answer",
                hint="Close every Chrome window that uses the dedicated profile and retry.",
                reason="chromeNotReady",
            )
        app.sleep(0.5)
        waited += 0.5


def _open_browser(app: AppContext, endpoint: str, port: int, no_launch: bool, url: str) -> bool:
    """Make sure a Chrome answers at ``endpoint`` with ``url`` open. True if it was started here."""
    if cdp.alive(endpoint):
        cdp.open_tab(endpoint, url)
        return False
    if no_launch:
        raise SetupError(
            f"No browser answers at {endpoint}",
            hint="Drop --no-launch to let the CLI start Chrome.",
            reason="browserUnreachable",
        )
    chrome = cdp.find_chrome(app.env)
    if chrome is None:
        raise SetupError(
            "Chrome was not found",
            hint="Install Google Chrome or Chromium, or set SANITA_ER_CHROME to its path.",
            reason="chromeNotFound",
        )
    cdp.launch(chrome, urlparse(endpoint).port or port, cfg.browser_profile_dir(app.env), url)
    _wait_alive(app, endpoint)
    return True


def _wait_for(app: AppContext, wait: int, attempt: Callable[[], T | None]) -> T:
    started = app.now()
    while True:
        found = attempt()
        if found is not None:
            return found
        if (app.now() - started).total_seconds() > wait:
            raise SetupError(
                "The sign-in was not completed in time",
                hint="Run `sanita-er auth login` again and finish the SPID/CIE steps.",
                reason="loginTimeout",
            )
        app.sleep(POLL_SECONDS)


def _fse_attempt(app: AppContext, endpoint: str) -> Callable[[], Tokens | None]:
    def attempt() -> Tokens | None:
        raw = cdp.fse_tokens(endpoint)
        if raw is None:
            return None
        tokens = Tokens.from_browser(raw, app.now())
        # A tab left open from an earlier sign-in holds tokens that are no longer good.
        return tokens if expires_at(tokens.refresh) > app.now().timestamp() else None

    return attempt


def _cupweb_attempt(app: AppContext, endpoint: str) -> Callable[[], list[dict[str, object]] | None]:
    last_state: tuple[str, tuple[str, ...]] | None = None

    def attempt() -> list[dict[str, object]] | None:
        nonlocal last_state
        urls = tuple(cdp.tab_urls(endpoint))
        if not any(cdp.is_cupweb_url(u) for u in urls):
            return None
        cookies = cdp.cupweb_cookies(endpoint)
        sid = next((str(c["value"]) for c in cookies if c["name"] == session.SESSION_COOKIE), "")
        state = (sid, urls)
        if not sid or state == last_state:
            return None
        last_state = state
        return cookies if _probe(app, cookies) else None

    return attempt


@group.command("login")
@click.option(
    "--only",
    type=click.Choice(["fse", "cupweb"]),
    default=None,
    help="Sign in to one service only. Default: both, with a single SPID/CIE sign-in.",
)
@click.option(
    "--port", type=click.IntRange(1024, 65535), default=cdp.DEFAULT_PORT, show_default=True
)
@click.option(
    "--cdp",
    "cdp_url",
    default=None,
    metavar="URL",
    help="Use a Chrome already running with --remote-debugging-port (loopback only).",
)
@click.option(
    "--timeout", default="5m", show_default=True, help="How long to wait for each sign-in."
)
@click.option("--no-launch", is_flag=True, help="Do not start Chrome; only use a running one.")
@click.option("--keep-browser", is_flag=True, help="Leave the dedicated Chrome open afterwards.")
@pass_app
def login(
    app: AppContext,
    only: str | None,
    port: int,
    cdp_url: str | None,
    timeout: str,
    no_launch: bool,
    keep_browser: bool,
) -> None:
    """Open Chrome on the sign-in page, wait for you to finish, and save the sessions.

    You sign in with SPID or CIE yourself, in a browser profile that is not your everyday one. The
    FSE comes first; CUPWeb is then opened in the same window and normally needs no second sign-in.
    The FSE session lasts one hour at most.
    """
    endpoint = validation.loopback_url(cdp_url or f"http://127.0.0.1:{port}")
    wait = validation.parse_duration(timeout)
    services = [only] if only else ["fse", "cupweb"]
    launched = False
    result: dict[str, object] = {"loggedIn": True, "services": services}
    for service in services:
        url = FSE_LOGIN if service == "fse" else LOGIN_ENTRY
        launched = _open_browser(app, endpoint, port, no_launch, url) or launched
        info(f"Sign in to {LABELS[service]} with SPID or CIE in the Chrome window. Waiting...")
        if service == "fse":
            tokens = _wait_for(app, wait, _fse_attempt(app, endpoint))
            app.token_store.save(tokens)
            result["fseUntil"] = _until(app, tokens)
        else:
            cookies = _wait_for(app, wait, _cupweb_attempt(app, endpoint))
            app.store.new(cookies, app.now(), profile=session.SELF)
    closed = False
    if launched and not keep_browser:
        cdp.close_browser(endpoint)
        closed = True
    result["browserClosed"] = closed
    app.printer.item(result)


def _until(app: AppContext, tokens: Tokens) -> str:
    moment = datetime.fromtimestamp(expires_at(tokens.refresh), app.now().tzinfo)
    return moment.isoformat(timespec="seconds")


@group.command("import")
@pass_app
def import_cookie(app: AppContext) -> None:
    """Save a JSESSIONID copied from a browser you are already signed in with.

    The value is read from SANITA_ER_JSESSIONID or from standard input (hidden when typing),
    never from an argument, so it does not end up in the shell history.
    """
    value = app.env.get("SANITA_ER_JSESSIONID")
    if not value:
        value = (
            click.prompt("JSESSIONID", hide_input=True)
            if sys.stdin.isatty()
            else sys.stdin.readline()
        )
    value = value.strip()
    if not _COOKIE_VALUE_RE.match(value):
        raise SetupError("That does not look like a JSESSIONID", reason="invalidCookie")
    cookies: list[dict[str, object]] = [
        {
            "name": session.SESSION_COOKIE,
            "value": value,
            "domain": "www.cupweb.it",
            "path": "/cup_web_regionale/",
        }
    ]
    if not _probe(app, cookies):
        raise LoginRequired("CUPWeb does not accept that JSESSIONID (expired or not signed in)")
    data = app.store.new(cookies, app.now(), profile=session.UNKNOWN)
    app.printer.item({"loggedIn": True, "savedAt": data.saved_at, "profile": data.profile})


@group.command("status")
@click.option("--offline", is_flag=True, help="Only read the saved files, do not ask the services.")
@pass_app
def status(app: AppContext, offline: bool) -> None:
    """Which sessions are saved, and are they still accepted? Secrets are never shown."""
    app.printer.item({"fse": _fse_status(app, offline), "cupweb": _cupweb_status(app, offline)})


def _fse_status(app: AppContext, offline: bool) -> dict[str, object]:
    tokens = app.token_store.load()
    if tokens is None:
        return {"saved": False, "loggedIn": None, "hint": _SIGN_IN}
    result: dict[str, object] = {"saved": True, "until": _until(app, tokens)}
    logged_in: bool | None = expires_at(tokens.refresh) > app.now().timestamp()
    if logged_in and not offline:
        try:
            app.fse.renew()
            app.fse.call("profile.features")
        except LoginRequired:
            logged_in = False
    result["loggedIn"] = logged_in
    if not logged_in:
        result["hint"] = _SIGN_IN
    return result


def _cupweb_status(app: AppContext, offline: bool) -> dict[str, object]:
    data = app.store.load()
    result: dict[str, object] = session.describe(data)
    logged_in: bool | None = None
    if data is not None and data.has_session_cookie and not offline:
        app.cupweb.attach()
        logged_in = app.cupweb.check_session()
        if logged_in:
            app.cupweb.persist()
    result["loggedIn"] = logged_in
    if logged_in is False or data is None:
        result["hint"] = _SIGN_IN
    return result


@group.command("logout")
@click.option("--remote", is_flag=True, help="Also end the session on CUPWeb's side.")
@pass_app
def logout(app: AppContext, remote: bool) -> None:
    """Delete the saved sessions (and optionally end the CUPWeb one on the server)."""
    ended = False
    if remote and app.store.load() is not None:
        app.cupweb.attach()
        app.cupweb.logout()
        ended = True
    removed = [app.store.delete(), app.token_store.delete()]
    app.printer.item({"removedLocalSession": any(removed), "endedRemoteSession": ended})


COMMANDS = [group]
