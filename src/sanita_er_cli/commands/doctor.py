"""``sanita-er doctor``: is everything the CLI depends on in place and as expected?"""

from __future__ import annotations

import importlib.util
from collections.abc import Callable

import click
import requests

from sanita_er_cli import cdp, views
from sanita_er_cli.commands._common import pass_app
from sanita_er_cli.context import AppContext
from sanita_er_cli.cupweb import CHECK_PAGE, HOME_URL, LOGIN_ENTRY, CupWeb, is_anonymous
from sanita_er_cli.errors import SaniError
from sanita_er_cli.fse import LOGIN_ENTRY as FSE_LOGIN
from sanita_er_cli.fse import expires_at
from sanita_er_cli.http import BASE_URL, USER_AGENT, Http


def _run(name: str, fn: Callable[[], str]) -> dict[str, object]:
    try:
        return {"check": name, "ok": True, "detail": fn()}
    except SaniError as exc:
        return {"check": name, "ok": False, "detail": exc.message}


def _expect(condition: bool, message: str) -> str:
    if not condition:
        raise SaniError(message)
    return message


@click.command("doctor")
@click.option("--offline", is_flag=True, help="Only check local things, do not touch the network.")
@pass_app
def command(app: AppContext, offline: bool) -> None:
    """Check the local setup and, unless --offline, that the services look as the CLI expects."""
    checks: list[dict[str, object]] = []

    def websocket_check() -> str:
        found = importlib.util.find_spec("websocket") is not None
        return (
            "websocket-client installed"
            if found
            else "websocket-client missing: `auth login` needs the [browser] extra"
        )

    def chrome_check() -> str:
        chrome = cdp.find_chrome(app.env)
        return f"Chrome at {chrome}" if chrome else "Chrome not found (needed by `auth login`)"

    def session_check() -> str:
        data = app.store.load()
        if data is None:
            return "no saved session (run `sanita-er auth login`)"
        return f"session saved {data.saved_at}, profile {data.profile}"

    def fse_session_check() -> str:
        tokens = app.token_store.load()
        if tokens is None:
            return "no saved session (run `sanita-er auth login`)"
        ok = expires_at(tokens.refresh) > app.now().timestamp()
        return "session saved" if ok else "the saved session has expired"

    checks.append(_run("local: websocket-client", websocket_check))
    checks.append(_run("local: Chrome", chrome_check))
    checks.append(_run("local: CUPWeb session", session_check))
    checks.append(_run("local: FSE session", fse_session_check))

    if not offline:
        anon = CupWeb(Http(sleep=app.sleep), app.store, app.now)

        def fse_app() -> str:
            try:
                page = requests.get(FSE_LOGIN, timeout=20, headers={"User-Agent": USER_AGENT})
            except requests.RequestException as exc:
                raise SaniError(f"could not reach the FSE: {type(exc).__name__}") from exc
            return _expect(
                page.status_code == 200 and "<app-root" in page.text,
                "the FSE web app is where the CLI expects it",
            )

        checks.append(_run("fse: web app", fse_app))

        def home() -> str:
            page = anon.http.get(HOME_URL)
            return _expect(page.status == 200, "CUPWeb home answers HTTP 200")

        def login_entry() -> str:
            page = anon.http.get(HOME_URL)
            return _expect(
                LOGIN_ENTRY.rsplit("/", 1)[-1] in page.text,
                "the home page links to the sign-in (startCWR.htm?contratto=SSN)",
            )

        def redirect() -> str:
            page = anon.http.get(f"{BASE_URL}/{CHECK_PAGE}")
            return _expect(
                is_anonymous(page),
                "a protected page sends anonymous visitors to the login, as the CLI expects",
            )

        def live_session() -> str:
            data = app.store.load()
            if data is None or not data.has_session_cookie:
                return "no saved session to test"
            app.cupweb.attach()
            ok = app.cupweb.check_session()
            if not ok:
                raise SaniError("the saved session is no longer valid: run `sanita-er auth login`")
            return "the saved session is valid"

        checks.append(_run("cupweb: home page", home))
        checks.append(_run("cupweb: sign-in link", login_entry))
        checks.append(_run("cupweb: login redirect", redirect))
        checks.append(_run("cupweb: saved session", live_session))
    ok = all(bool(c["ok"]) for c in checks)
    app.printer.items(checks, views.CHECKS, kind="checks", extra={"ok": ok})


COMMANDS = [command]
