"""``sanita-er auth``: sign in through a browser, import a cookie, check or drop the session."""

from __future__ import annotations

import re
import sys
from urllib.parse import urlparse

import click

from sanita_er_cli import cdp, session, validation
from sanita_er_cli import config as cfg
from sanita_er_cli.commands._common import pass_app
from sanita_er_cli.context import AppContext
from sanita_er_cli.cupweb import LOGIN_ENTRY, CupWeb
from sanita_er_cli.errors import LoginRequired, SetupError
from sanita_er_cli.http import Http
from sanita_er_cli.output import info

_COOKIE_VALUE_RE = re.compile(r"^[A-Za-z0-9._-]{16,200}$")
POLL_SECONDS = 2.0


@click.group("auth")
def group() -> None:
    """Sign in to CUPWeb (SPID or CIE, in a browser) and manage the saved session."""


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


@group.command("login")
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
    "--timeout", default="5m", show_default=True, help="How long to wait for the sign-in."
)
@click.option("--no-launch", is_flag=True, help="Do not start Chrome; only use a running one.")
@click.option("--keep-browser", is_flag=True, help="Leave the dedicated Chrome open afterwards.")
@pass_app
def login(
    app: AppContext,
    port: int,
    cdp_url: str | None,
    timeout: str,
    no_launch: bool,
    keep_browser: bool,
) -> None:
    """Open Chrome on the CUPWeb sign-in, wait for you to finish, and save the session.

    The browser uses a profile of its own, not your everyday one. When CUPWeb accepts the
    session the cookies are saved (mode 0600), and the dedicated Chrome is closed.
    """
    endpoint = validation.loopback_url(cdp_url or f"http://127.0.0.1:{port}")
    wait = validation.parse_duration(timeout)
    launched = False
    if not cdp.alive(endpoint):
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
        cdp.launch(
            chrome, urlparse(endpoint).port or port, cfg.browser_profile_dir(app.env), LOGIN_ENTRY
        )
        launched = True
        _wait_alive(app, endpoint)
    info("Sign in to CUPWeb with SPID or CIE in the Chrome window. Waiting...")

    started = app.now()
    last_state: tuple[str, tuple[str, ...]] | None = None
    while True:
        urls = tuple(cdp.tab_urls(endpoint))
        if any(cdp.is_cupweb_url(u) for u in urls):
            cookies = cdp.cupweb_cookies(endpoint)
            sid = next(
                (str(c["value"]) for c in cookies if c["name"] == session.SESSION_COOKIE), ""
            )
            state = (sid, urls)
            if sid and state != last_state:
                last_state = state
                if _probe(app, cookies):
                    break
        if (app.now() - started).total_seconds() > wait:
            raise SetupError(
                "The sign-in was not completed in time",
                hint="Run `sanita-er auth login` again and finish the SPID/CIE steps.",
                reason="loginTimeout",
            )
        app.sleep(POLL_SECONDS)

    data = app.store.new(cookies, app.now(), profile=session.SELF)
    closed = False
    if launched and not keep_browser:
        cdp.close_browser(endpoint)
        closed = True
    app.printer.item(
        {
            "loggedIn": True,
            "savedAt": data.saved_at,
            "profile": data.profile,
            "browserClosed": closed,
        }
    )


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
@click.option("--offline", is_flag=True, help="Only read the saved file, do not ask CUPWeb.")
@pass_app
def status(app: AppContext, offline: bool) -> None:
    """Is a session saved, and does CUPWeb still accept it? Cookie values are never shown."""
    data = app.store.load()
    result = session.describe(data)
    logged_in: bool | None = None
    if data is not None and data.has_session_cookie and not offline:
        app.cupweb.attach()
        logged_in = app.cupweb.check_session()
        if logged_in:
            app.cupweb.persist()
    result["loggedIn"] = logged_in
    if logged_in is False:
        result["hint"] = "The session expired: run `sanita-er auth login`."
    elif data is None:
        result["hint"] = "Not signed in: run `sanita-er auth login`."
    app.printer.item(result)


@group.command("logout")
@click.option("--remote", is_flag=True, help="Also end the session on CUPWeb's side.")
@pass_app
def logout(app: AppContext, remote: bool) -> None:
    """Delete the saved session (and optionally end it on CUPWeb)."""
    ended = False
    if remote and app.store.load() is not None:
        app.cupweb.attach()
        app.cupweb.logout()
        ended = True
    removed = app.store.delete()
    app.printer.item({"removedLocalSession": removed, "endedRemoteSession": ended})


COMMANDS = [group]
