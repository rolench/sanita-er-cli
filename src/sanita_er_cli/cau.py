"""The CAU (Centri di Assistenza e Urgenza): where they are, when they open, which is nearest.

The region's guide to services lists them, without login and without any figure about waiting.
Opening hours are free text written by each health authority: what is not understood for certain is
``unknown``, never a guess, and the original text always goes with the answer.

Distances are straight lines between town centres (coordinates from Wikidata, CC0), computed here:
the place the user gives never leaves the computer.
"""

from __future__ import annotations

import html
import json
import math
import re
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import cache
from importlib import resources
from typing import Any
from zoneinfo import ZoneInfo

import requests

from sanita_er_cli.errors import NetworkError, SaniError, UpstreamError, ValidationError
from sanita_er_cli.http import USER_AGENT
from sanita_er_cli.validation import normalize

HOST = "https://guidaservizi.fascicolo-sanitario.it"
LIST_URL = f"{HOST}/menu/cau"
TIMEOUT_SECONDS = 20.0
WORKERS = 4
ROME = ZoneInfo("Europe/Rome")

OPEN, CLOSED, UNKNOWN = "open", "closed", "unknown"
NOTICE = (
    "For minor urgent problems only: in an emergency call 112 or 118. Hours are the published ones "
    "and local holidays are not considered: check before you go. No website has the waits; "
    "for Romagna the app 'Pronto Soccorso Romagna' shows the patients waiting."
)
# When to choose a CAU: the region's own examples, kept in Italian. Not a triage.
WHEN_CAU = (
    "lesioni o dolori agli arti",
    "eritemi e irritazioni cutanee",
    "punture di insetti",
    "febbre e sintomi influenzali",
    "lombalgia",
    "dolori articolari o muscolari",
    "dolori addominali lievi o moderati",
    "coliche",
    "nausea o vomito",
    "traumi lievi",
    "ferite superficiali",
    "tumefazioni",
    "medicazioni",
    "consulto su terapie e prescrizioni",
)
WHEN_112 = (
    "dolore al petto",
    "gravi difficoltà respiratorie",
    "trauma grave",
    "perdita di coscienza",
    "difficoltà improvvisa a parlare o a muovere un arto",
    "mal di testa improvviso e insolito",
)
WHEN_ADVICE = (
    "These are the region's examples, not a triage: they cannot judge a real case. "
    "If in doubt, call 112 (118 reaches it too)."
)
WHEN_SOURCES = (
    "https://salute.regione.emilia-romagna.it/emergenzaurgenza",
    "https://salute.regione.emilia-romagna.it/emergenzaurgenza/domande-frequenti",
    "https://salute.regione.emilia-romagna.it/emergenzaurgenza/quando/list-of-symptoms-treated-in-cau",
    "https://salute.regione.emilia-romagna.it/normativa-e-documentazione/materiale-informativo/cau/"
    "cau_brochure.pdf",
)
PROVINCES = {
    "piacenza": "PC",
    "parma": "PR",
    "reggio emilia": "RE",
    "modena": "MO",
    "bologna": "BO",
    "ferrara": "FE",
    "ravenna": "RA",
    "forli cesena": "FC",
    "rimini": "RN",
}

# ---------------------------------------------------------------------- opening hours

DAYS = ("lun", "mar", "mer", "gio", "ven", "sab", "dom")
_DAY = (
    r"\b(lun(?:edi)?|mar(?:tedi)?|mer(?:coledi)?|gio(?:vedi)?|ven(?:erdi)?|sab(?:ato)?|"
    r"dom(?:enica)?)\b"
)
_DAY_RANGE = re.compile(_DAY + r"\s*(?:-|al?)\s*" + _DAY)
_TIME = r"(\d{1,2})(?:[.:](\d{2}))?"
_CLOCK = r"(\d{1,2})[.:](\d{2})"
_SPANS = (
    re.compile(rf"\bdalle\s+(?:ore\s+)?{_TIME}\s+alle\s+(?:ore\s+)?{_TIME}\b"),
    re.compile(rf"\b{_CLOCK}\s*-\s*{_CLOCK}\b"),
)
_ALL_DAY = re.compile(r"\bh\s*/?\s*24\b|\b24\s*(?:h|ore)\s*(?:su|al)\s*(?:24|giorno)\b")
_EVERY_DAY = re.compile(r"\btutti i giorni\b|\b7 giorni su 7\b")
_LAST_ENTRY = re.compile(rf"ultima accettazione\s+(?:alle\s+)?(?:ore\s+)?{_CLOCK}")
# Sentences about what happens near closing time or at night, when one has to phone.
_ASIDE = re.compile(r"orario di chiusura|a partire dalle|\bcontattare\b|\btelefonare\b")
_BREAK = re.compile(r"\n|;|\.\s+(?=[A-Z])|(?=L'orario di chiusura)")

DAY = 24 * 60


@dataclass(frozen=True)
class Rule:
    """Opening times (minutes from midnight) and the days they are for; no days: not stated."""

    days: frozenset[int]
    holidays: bool
    eves: bool
    start: int
    end: int
    stated: bool = True


def _days(text: str) -> tuple[frozenset[int], bool, bool] | None:
    """Weekdays, holidays and days before a holiday named in a line; ``None`` if it names none."""
    if _EVERY_DAY.search(text):
        return frozenset(range(7)), True, True
    days: set[int] = set()
    for first, last in _DAY_RANGE.findall(text):
        a, b = DAYS.index(first[:3]), DAYS.index(last[:3])
        days |= {(a + i) % 7 for i in range((b - a) % 7 + 1)}
    days |= {DAYS.index(d[:3]) for d in re.findall(_DAY, _DAY_RANGE.sub(" ", text))}
    if not days and "ferial" in text:
        days = set(range(6))
    holidays = len(days) == 7 or bool(re.search(r"\bfestiv", text))
    eves = "prefestiv" in text
    return (frozenset(days), holidays, eves) if days or holidays or eves else None


def parse_hours(text: str) -> list[Rule] | None:
    """The rules in a text, or ``None`` when some part of it is not understood."""
    rules: list[Rule] = []
    current: tuple[frozenset[int], bool, bool] | None = None
    for raw in _BREAK.split(text):
        line = _plain(raw)
        if not line or _ASIDE.search(line):
            continue
        last = _LAST_ENTRY.search(line)
        line = _LAST_ENTRY.sub(" ", line)
        current = _days(line) or current
        spans: list[tuple[int, int]] = []
        for pattern in _SPANS:
            for h1, m1, h2, m2 in pattern.findall(line):
                start, end = int(h1) * 60 + int(m1 or 0), int(h2) * 60 + int(m2 or 0)
                if start >= DAY or end > DAY or int(m1 or 0) > 59 or int(m2 or 0) > 59:
                    return None
                spans.append((start, end if end > start else end + DAY))
            line = pattern.sub(" ", line)
        # "24 hours a day (from 8 to 8 of the next day)": the explicit times are the exact ones
        if not spans and _ALL_DAY.search(line):
            spans = [(0, DAY)]
        if re.search(_CLOCK, line) or (last and len(spans) != 1):
            return None
        for start, end in spans:
            if last:
                end = int(last[1]) * 60 + int(last[2])
                if end <= start:
                    return None
            days, holidays, eves = current or (frozenset(range(7)), True, True)
            whole = (start, end) == (0, DAY)
            rules.append(Rule(days, holidays, eves, start, end, current is not None or whole))
    return rules or None


def _plain(text: str) -> str:
    """Lower case, no accents, plain dashes; digits and punctuation stay."""
    table = str.maketrans("àèéìòù\u2013\u2014\u2019", "aeeiou--'")
    return " ".join(text.lower().translate(table).split())


def _easter(year: int) -> date:
    """Gregorian Easter (anonymous algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    k = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * k) // 451
    month, day = divmod(h + k - 7 * m + 114, 31)
    return date(year, month, day + 1)


FIXED_HOLIDAYS = frozenset(
    (int(d[:2]), int(d[3:]))
    for d in [
        "01-01",
        "01-06",
        "04-25",
        "05-01",
        "06-02",
        "08-15",
        "10-04",
        "11-01",
        "12-08",
        "12-25",
        "12-26",
    ]
)


def is_holiday(day: date) -> bool:
    """Sundays and national holidays. Patron saints are local and not known here."""
    return (
        day.weekday() == 6
        or (day.month, day.day) in FIXED_HOLIDAYS
        or day == _easter(day.year) + timedelta(days=1)
    )


def _rules_of(day: date, rules: Sequence[Rule]) -> list[Rule] | None:
    """The rules for a date; ``None`` when the text does not say (a holiday it never mentions)."""
    by_name = [r for r in rules if day.weekday() in r.days]
    if is_holiday(day):
        special = [r for r in rules if r.holidays]
        if special or day.weekday() == 6:
            return special or by_name
        return None
    if day.weekday() == 5 or is_holiday(day + timedelta(days=1)):
        special = [r for r in rules if r.eves]
        return special or by_name
    return by_name


def state_at(rules: Sequence[Rule] | None, moment: datetime) -> tuple[str, str | None]:
    """``open``, ``closed`` or ``unknown``, and until when new patients are taken (``HH:MM``)."""
    if rules is None:
        return UNKNOWN, None
    local = moment.astimezone(ROME)
    now = local.hour * 60 + local.minute
    doubt = False
    until: int | None = None
    # yesterday counts too: some open in the afternoon and close the next morning
    for day, minute in ((local.date(), now), (local.date() - timedelta(days=1), now + DAY)):
        today = _rules_of(day, rules)
        if today is None:
            doubt = doubt or minute < DAY or any(r.end > DAY for r in rules)
            continue
        for rule in today:
            if rule.start <= minute < rule.end:
                if not rule.stated:
                    doubt = True
                    continue
                until = max(until or 0, rule.end - (DAY if minute >= DAY else 0))
                if (rule.start, rule.end) == (0, DAY):
                    return OPEN, None
    if until is not None:
        hour = 24 if until == DAY else until // 60 % 24
        return OPEN, f"{hour:02d}:{until % 60:02d}"
    return (UNKNOWN if doubt else CLOSED), None


# ---------------------------------------------------------------------- places


@dataclass(frozen=True)
class Place:
    name: str
    province: str
    latitude: float
    longitude: float


@cache
def municipalities() -> tuple[Place, ...]:
    text = (resources.files("sanita_er_cli") / "data" / "municipalities.json").read_text("utf-8")
    return tuple(Place(*row) for row in json.loads(text))


def _town(name: str, province: str | None = None) -> list[Place]:
    wanted = normalize(name)
    pool = [p for p in municipalities() if province in (None, p.province)]
    exact = [p for p in pool if normalize(p.name) == wanted]
    return exact or [p for p in pool if wanted in normalize(p.name)]


def find_place(text: str) -> Place:
    """A municipality of the region, or ``LAT,LON``."""
    numbers = re.fullmatch(r"\s*(-?\d{1,2}(?:\.\d+)?)\s*,\s*(-?\d{1,3}(?:\.\d+)?)\s*", text)
    if numbers:
        latitude, longitude = float(numbers[1]), float(numbers[2])
        if not (43 <= latitude <= 46 and 8.5 <= longitude <= 13.5):
            raise ValidationError(
                "These coordinates are not in or near Emilia-Romagna",
                hint="Write latitude,longitude, e.g. 44.65,10.93.",
            )
        return Place("the given point", "", latitude, longitude)
    found = _town(text)
    if len(found) == 1:
        return found[0]
    names = ", ".join(f"{p.name} ({p.province})" for p in found[:8])
    raise ValidationError(
        f"{'Several municipalities match' if found else 'No municipality matches'} {text!r}",
        hint=f"Be more specific: {names}" if found else "Use a municipality of Emilia-Romagna.",
        reason="ambiguousName" if found else "notFound",
    )


def distance_km(a: Place, b: Place) -> float:
    """Great-circle distance: roads are longer, above all in the mountains."""
    lat1, lat2 = math.radians(a.latitude), math.radians(b.latitude)
    dlat, dlon = lat2 - lat1, math.radians(b.longitude - a.longitude)
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


# ---------------------------------------------------------------------- pages


@dataclass
class Centre:
    id: str
    kind: str  # "cau", or "aft": the surgeries of family doctors the guide lists with them
    municipality: str
    province: str
    distance: float | None = None
    site: str | None = None
    address: str | None = None
    hours: str | None = None
    phones: list[str] = field(default_factory=list)
    state: str = UNKNOWN
    until: str | None = None

    @property
    def url(self) -> str:
        return f"{HOST}/dettaglio/luogo/{self.id}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "municipality": self.municipality,
            "province": self.province,
            "type": self.kind,
            "state": self.state,
            "acceptsUntil": self.until,
            "distanceKm": None if self.distance is None else round(self.distance, 1),
            "site": self.site,
            "address": self.address,
            "hours": self.hours,
            "phones": self.phones,
            "url": self.url,
        }


def _error(problem: str) -> UpstreamError:
    return UpstreamError(
        f"Guide to services: {problem}",
        service="cau",
        reason="unexpectedFormat",
        hint=f"The page may have changed. Check {LIST_URL}",
    )


def _lines(fragment: str) -> list[str]:
    """The visible lines of a piece of page."""
    fragment = re.sub(r"\s+", " ", re.sub(r"<!--.*?-->", "", fragment, flags=re.S))
    text = html.unescape(re.sub(r"<(?:br|/?p|/?div|/li)\b[^>]*>", "\n", fragment, flags=re.I))
    # some texts contain tags written as entities
    text = html.unescape(re.sub(r"</?[a-z][^>]*>", " ", text.replace("</p>", "\n"), flags=re.I))
    return [line for line in (" ".join(raw.split()) for raw in text.split("\n")) if line]


_ENTRY = re.compile(
    r"Provincia di ([^<]+)</span>|/dettaglio/luogo/(\d+)\"[^>]*>([^<]*)\(([^()<]+)\)\s*</a>"
)


def parse_list(page: str) -> list[Centre]:
    province = None
    found: list[Centre] = []
    for match in _ENTRY.finditer(page):
        if match[1]:
            name = html.unescape(match[1])
            province = PROVINCES.get(normalize(name))
            if province is None:
                raise _error(f"unknown province {name.strip()!r}")
            continue
        if province is None:
            raise _error("a centre comes before any province")
        town = html.unescape(match[4]).strip()
        known = _town(town, province)
        kind = "aft" if "aft" in normalize(html.unescape(match[3])).split() else "cau"
        found.append(Centre(match[2], kind, known[0].name if known else town.title(), province))
    if not found or len(found) != len(re.findall(r"/dettaglio/luogo/\d+", page)):
        raise _error("the list of centres is not as expected")
    return found


def _section(page: str, icon: str) -> str:
    """From an icon to the next one: the pages have no better structure."""
    match = re.search(rf'<i class="fa {icon}"></i>(.*?)(?=<i class="fa |</main>)', page, re.S)
    return match[1] if match else ""


def parse_detail(page: str, centre: Centre, moment: datetime) -> None:
    road, clock = _lines(_section(page, "fa-road")), _lines(_section(page, "fa-clock"))
    if not road or not clock:
        raise _error(f"no address or hours for {centre.municipality}")
    postcode = next((m[0] for line in road[1:] if (m := re.match(r"\d{5}\b", line))), None)
    centre.address = ", ".join(x for x in (road[0], postcode) if x)
    heading = re.search(r"<h2>.*?</h2>\s*<h5>\((.*?)\)</h5>", page, re.S)
    centre.site = " ".join(html.unescape(heading[1]).split()) if heading else None
    hours: list[str] = []
    for line in clock:
        text = re.sub(r"^(?:Orari$|(?:- )?Apertura al pubblico:|- Informazioni:)\s*", "", line)
        text = re.sub(r"^Apertura al pubblico:\s*", "", text)
        if text and text not in hours:
            hours.append(text)
    centre.hours = "\n".join(hours) or None
    centre.phones = [
        line
        for line in _lines(_section(page, "fa-phone"))
        if re.search(r"\d{5}", line.replace(" ", "")) and not line.startswith("Fax")
    ]
    centre.state, centre.until = state_at(parse_hours("\n".join(hours)), moment)


# ---------------------------------------------------------------------- network


@dataclass
class Report:
    centres: list[Centre]
    failed: list[dict[str, Any]]
    more: bool


class Guide:
    """Reads the guide: one fixed host, no redirects, no cookies, no retries."""

    def __init__(self, now: Callable[[], datetime]) -> None:
        self._now = now

    def _get(self, url: str) -> str:
        try:
            response = requests.get(
                url,
                headers={"User-Agent": USER_AGENT},
                timeout=TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise NetworkError(
                f"Could not reach the guide to services: {type(exc).__name__}",
                hint=f"Retry later or open {LIST_URL}",
                details={"service": "cau"},
            ) from None
        if response.status_code != 200:
            raise UpstreamError(
                f"The guide to services answered HTTP {response.status_code}",
                service="cau",
                http_status=response.status_code,
                hint=f"Retry later or open {LIST_URL}",
            )
        response.encoding = "utf-8"
        return response.text

    def _fill(self, centre: Centre) -> SaniError | None:
        try:
            parse_detail(self._get(centre.url), centre, self._now())
        except SaniError as exc:
            return exc
        return None

    def report(
        self,
        *,
        provinces: Iterable[str] = (),
        near: Place | None = None,
        name: str | None = None,
        only_open: bool = False,
        limit: int,
    ) -> Report:
        """The centres in order, reading only as many pages as the answer needs."""
        wanted, text = set(provinces), normalize(name or "")
        centres = [
            c
            for c in parse_list(self._get(LIST_URL))
            if (not wanted or c.province in wanted) and text in normalize(c.municipality)
        ]
        if near:
            for centre in centres:
                towns = _town(centre.municipality, centre.province)
                centre.distance = distance_km(near, towns[0]) if towns else None
            centres.sort(key=lambda c: math.inf if c.distance is None else c.distance)
        kept: list[Centre] = []
        failed: list[dict[str, Any]] = []
        errors: list[SaniError] = []
        step = max(WORKERS, min(limit, 2 * WORKERS))
        with ThreadPoolExecutor(WORKERS) as pool:
            for start in range(0, len(centres), step):
                if len(kept) > limit or (not only_open and len(kept) >= limit):
                    break
                batch = centres[start : start + step]
                for centre, error in zip(batch, pool.map(self._fill, batch), strict=True):
                    if error:
                        errors.append(error)
                        failed.append(
                            {
                                "municipality": centre.municipality,
                                "reason": error.reason,
                                "message": error.message,
                            }
                        )
                    if not only_open or centre.state == OPEN or error:
                        kept.append(centre)
                if errors and len(errors) == len(kept) == start + len(batch):
                    raise errors[0]
        total = len(kept) if only_open else len(centres)
        return Report(kept[:limit], failed, total > limit)
