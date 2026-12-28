"""The CUPWeb client: session check, profile switch and the read-only pages the CLI uses.

CUPWeb is a server-side wizard. Its state lives in the session, so a request for the first free
slots is a ``POST`` of the first wizard step. Nothing here submits a booking: the CLI never
goes beyond the list of first availabilities.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime

from sanita_er_cli import htmlutil, people, slots, validation
from sanita_er_cli.errors import LoginRequired, UpstreamError, ValidationError
from sanita_er_cli.http import BASE_URL, Http, Page
from sanita_er_cli.session import SELF, UNKNOWN, SessionData, SessionStore

LOGIN_ENTRY = f"{BASE_URL}/startCWR.htm?contratto=SSN"
HOME_URL = f"{BASE_URL}/main.htm"
CHECK_PAGE = "listaprenotazioni.htm"
PEOPLE_PAGE = "prenotazione.htm"
WIZARD_PAGE = "prenotazioneSpecialistica.htm"
ANON_MARKER = "se ti autentichi puoi anche"
ACTING_MARKER = "stai visualizzando i dati di"
_LABEL_RE = re.compile(r"^\s*prenotazioni di\s+", re.I)
_ROW_RE = re.compile(r"hid(\d+)$")
_SWITCH_RE = re.compile(r"switchuser\.htm\?[^\"']*relazioneTutelaIndex=(\d+)")


def is_anonymous(page: Page) -> bool:
    """True if CUPWeb sent us to its login or to the public home instead of the asked page."""
    if page.visited("login.htm"):
        return True
    return page.path == "main.htm" and ANON_MARKER in validation.normalize(
        htmlutil.visible_text(page.text)
    )


def shown_person(root: htmlutil.Node) -> str | None:
    """The name after "Stai visualizzando i dati di", or None on the account holder's own pages."""
    for node in root.find_all("span"):
        if validation.normalize(node.text()) == ACTING_MARKER and node.parent is not None:
            names = [n.text() for n in node.parent.find_all("span") if n is not node and n.text()]
            return names[0] if names else UNKNOWN
    return None


def _switch_links(root: htmlutil.Node) -> list[tuple[int, str]]:
    found: dict[int, str] = {}
    for anchor in root.find_all("a"):
        match = _SWITCH_RE.search(anchor.get("href"))
        if match:
            label = anchor.text() or anchor.get("title")
            found.setdefault(int(match.group(1)), _LABEL_RE.sub("", label))
    return sorted(found.items())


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
        """Whose data the last page showed: ``self`` or a name."""
        return self.data.profile if self.data else UNKNOWN

    def _people_page(self) -> htmlutil.Node:
        """Read the page that says who the session is acting for, and remember it."""
        page = self._guard(self.http.get(f"{BASE_URL}/{PEOPLE_PAGE}"))
        return self._note_person(page)

    def _note_person(self, page: Page) -> htmlutil.Node:
        root = htmlutil.parse(page.text)
        assert self.data is not None
        self.data.profile = shown_person(root) or SELF
        return root

    def use_person(self, wanted: str | None) -> None:
        """Act for a person given by name, or for the account holder.

        The active person lives in CUPWeb's session, so it is read from the page before and after
        the switch, never assumed. CUPWeb's own numbers are not exposed: they differ from the order
        of the FSE, and a wrong number opens somebody else's record.
        """
        root = self._people_page()
        own = wanted is None or wanted.strip().lower() in people.SELF_WORDS
        if self.profile != SELF and (own or not people.same_name(str(wanted), self.profile)):
            self._guard(self.http.get(f"{BASE_URL}/switchuser.htm"))
            root = self._people_page()
            if self.profile != SELF:
                raise UpstreamError("CUPWeb did not return to your own profile", reason="switch")
        if own or self.profile != SELF:
            return
        found = _switch_links(root)
        chosen = found[people.pick(str(wanted), [name for _index, name in found])]
        self._guard(self.http.get(f"{BASE_URL}/switchuser.htm?relazioneTutelaIndex={chosen[0]}"))
        self._people_page()
        if not people.same_name(chosen[1], self.profile):
            raise UpstreamError("CUPWeb did not switch to the requested person", reason="switch")

    # ------------------------------------------------------------------ slots

    def _slots_request(self, nre: str) -> Page:
        """Open the first step, tick the row of ``nre`` and ask for its first free slots.

        CUPWeb looks only at the position of the ticked row, in a list it keeps in the session: the
        number sent along is ignored. So the list is read again each time, for the active person.
        """
        first = self._guard(self.http.get(f"{BASE_URL}/{WIZARD_PAGE}"))
        person = self.profile
        root = self._note_person(first)
        if self.profile != person:
            raise UpstreamError(
                "CUPWeb is acting for a different person than expected",
                reason="wrongPerson",
                hint="Another command or window may have switched person: retry.",
            )
        rows: dict[str, str] = {}
        for node in root.find_all("input"):
            match = _ROW_RE.match(node.get("name"))
            if match:
                rows[node.get("value").strip().upper()] = match.group(1)
        if nre not in rows:
            raise ValidationError(
                f"CUPWeb does not list the prescription {nre} for the active person",
                hint="It lists specialist prescriptions only: check --as, or use --authority to "
                "ask the FSE, which also knows laboratory ones.",
                reason="unknownPrescription",
            )
        index = rows[nre]
        form = {
            f"listaImpegnative[{index}].selezionata": "on",
            f"hid{index}": nre,
            "_target1": "Prenota",
        }
        return self._guard(self.http.post(f"{BASE_URL}/{WIZARD_PAGE}", form))

    def slots(self, nre: str) -> tuple[slots.SlotsPage, Page]:
        """First available slots for a prescription, and the raw page they were read from."""
        page = self._slots_request(nre)
        parsed = slots.parse_slots_page(page.text)
        if parsed.state in {slots.STATE_UNKNOWN, slots.STATE_EMPTY}:
            # CUPWeb can answer "no slots" by mistake: ask again,
            # once, before believing it.
            page = self._slots_request(nre)
            parsed = slots.parse_slots_page(page.text)
        shown = parsed.recipe.nre
        if shown != nre and (shown or parsed.slots):
            raise UpstreamError(
                "CUPWeb answered about a different prescription: the result was discarded",
                reason="wrongPrescription",
                hint="Do not run two CUPWeb commands at the same time, then retry.",
            )
        return parsed, page

    def logout(self) -> None:
        self.http.get(f"{BASE_URL}/logout.htm")


def unexpected(page: Page, what: str) -> UpstreamError:
    return UpstreamError(
        f"CUPWeb returned a page the CLI does not understand ({what})",
        reason="unexpectedPage",
        hint="CUPWeb may have changed. Re-run with --save-html FILE and open an issue "
        "(remove personal data from the file first).",
    )
