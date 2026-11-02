"""The CUPWeb client: session check, profile switch and the read-only pages the CLI uses.

CUPWeb is a server-side wizard. Its state lives in the session, so a request for the first free
slots is a ``POST`` of the first wizard step. Nothing here submits a booking: the CLI never
goes beyond the list of first availabilities.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sanita_er_cli import htmlutil, slots, tables, validation
from sanita_er_cli.errors import LoginRequired, UpstreamError
from sanita_er_cli.http import BASE_URL, Http, Page
from sanita_er_cli.session import SELF, UNKNOWN, SessionData, SessionStore

LOGIN_ENTRY = f"{BASE_URL}/startCWR.htm?contratto=SSN"
HOME_URL = f"{BASE_URL}/main.htm"
CHECK_PAGE = "listaprenotazioni.htm"
WIZARD_PAGE = "prenotazioneSpecialistica.htm"
ANON_MARKER = "se ti autentichi puoi anche"
_SWITCH_RE = re.compile(r"switchuser\.htm\?[^\"']*relazioneTutelaIndex=(\d+)")


def is_anonymous(page: Page) -> bool:
    """True if CUPWeb sent us to its login or to the public home instead of the asked page."""
    if page.visited("login.htm"):
        return True
    return page.path == "main.htm" and ANON_MARKER in validation.normalize(
        htmlutil.visible_text(page.text)
    )


class CupWeb:
    def __init__(self, http: Http, store: SessionStore, now: Callable[[], datetime]) -> None:
        self.http = http
        self.store = store
        self.now = now
        self.data: SessionData | None = None

    # ------------------------------------------------------------------ session

    def attach(self) -> SessionData:
        """Load the saved session into the HTTP client (raises LoginRequired if there is none)."""
        self.data = self.store.require()
        self.http.set_cookies(self.data.cookies)
        return self.data

    def persist(self) -> None:
        """Save cookies the server may have rotated, and when the session was last seen valid."""
        if self.data is None:
            return
        cookies = self.http.export_cookies()
        if cookies:
            self.data.cookies = cookies
        self.data.validated_at = self.now().isoformat(timespec="seconds")
        self.store.save(self.data)

    def _guard(self, page: Page) -> Page:
        if is_anonymous(page):
            raise LoginRequired(
                "Your CUPWeb session has expired or was never valid",
                details={"service": "cupweb"},
            )
        return page

    def check_session(self) -> bool:
        """Ask a protected page whether the session is still signed in."""
        return not is_anonymous(self.http.get(f"{BASE_URL}/{CHECK_PAGE}"))

    # ------------------------------------------------------------------ profiles

    @property
    def profile(self) -> str:
        return self.data.profile if self.data else UNKNOWN

    def use_profile(self, index: int | None) -> None:
        """Make the session act for the delegation ``index`` (None = the account holder)."""
        assert self.data is not None
        wanted = SELF if index is None else str(index)
        if wanted == self.data.profile:
            return
        if index is None:
            if self.data.profile != UNKNOWN:
                raise LoginRequired(
                    "The session is acting for a delegation and cannot switch back by itself",
                    hint="Run `sanita-er auth login` again to return to your own profile.",
                    reason="switchBackUnsupported",
                )
            return
        self._guard(self.http.get(f"{BASE_URL}/switchuser.htm?relazioneTutelaIndex={index}"))
        self.data.profile = wanted

    def delegations(self) -> list[dict[str, Any]]:
        """The people the account holder can act for, from the user-switch links of the page."""
        found: dict[int, str] = {}
        for name in ("main.htm", "prenotazione.htm"):
            page = self._guard(self.http.get(f"{BASE_URL}/{name}"))
            for anchor in htmlutil.parse(page.text).find_all("a"):
                match = _SWITCH_RE.search(anchor.get("href"))
                if match:
                    found.setdefault(int(match.group(1)), anchor.text() or anchor.get("title"))
            if found:
                break
        return [{"index": i, "label": found[i]} for i in sorted(found)]

    # ------------------------------------------------------------------ slots

    def _slots_request(self, nre: str) -> Page:
        form = {
            "listaImpegnative[0].selezionata": "on",
            "hid0": nre,
            "_target1": "Prenota",
        }
        return self._guard(self.http.post(f"{BASE_URL}/{WIZARD_PAGE}", form))

    def slots(self, nre: str) -> tuple[slots.SlotsPage, Page]:
        """First available slots for a prescription, and the raw page they were read from."""
        page = self._slots_request(nre)
        parsed = slots.parse_slots_page(page.text)
        if parsed.state == slots.STATE_UNKNOWN:
            # The wizard may be left on a later step by a previous request: go back to the
            # first step and ask again, once.
            self._guard(self.http.get(f"{BASE_URL}/{WIZARD_PAGE}"))
            page = self._slots_request(nre)
            parsed = slots.parse_slots_page(page.text)
        return parsed, page

    # ------------------------------------------------------------------ other read-only pages

    def recipes(self) -> tuple[list[dict[str, Any]], Page]:
        page = self._guard(self.http.get(f"{BASE_URL}/{WIZARD_PAGE}"))
        return tables.extract_recipes(page.text), page

    def listing(self, name: str) -> tuple[list[dict[str, Any]], Page]:
        """Rows of a list page: ``listaprenotazioni.htm``, ``elencoPreliste.htm``..."""
        page = self._guard(self.http.get(f"{BASE_URL}/{name}"))
        return tables.extract_rows(page.text), page

    def logout(self) -> None:
        self.http.get(f"{BASE_URL}/logout.htm")


def unexpected(page: Page, what: str) -> UpstreamError:
    return UpstreamError(
        f"CUPWeb returned a page the CLI does not understand ({what})",
        reason="unexpectedPage",
        hint="CUPWeb may have changed. Re-run with --save-html FILE and open an issue "
        "(remove personal data from the file first).",
    )
