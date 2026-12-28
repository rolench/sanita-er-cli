"""Live state of the emergency departments (Pronto Soccorso, PS): who is waiting, by colour code.

Three health authorities publish it on the web, each in its own format; the others do not, and
no website has the figures of the CAU (for places and hours see ``cau.py``). Everything here is
anonymous, read-only and aggregated. InfoPS also has a lookup of single patients: never called.

A value a source does not give is ``None``, never zero. A payload that does not look as expected
is an error, never an empty list.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests

from sanita_er_cli.errors import NetworkError, SaniError, UpstreamError, ValidationError
from sanita_er_cli.http import USER_AGENT
from sanita_er_cli.validation import normalize

ALLOWED_HOSTS = frozenset({"www.auslromagna.it", "www.ausl.fe.it", "api-infops.aosp.bo.it"})
TIMEOUT_SECONDS = 15.0
STALE_AFTER = timedelta(hours=2)  # the smaller Ferrara hospitals are updated about once an hour
ROME = ZoneInfo("Europe/Rome")

NOTICE = (
    "Indicative figures, not a forecast of your wait: the most serious cases go first. "
    "In an emergency call 112 or 118."
)
APP_URL = "https://www.auslromagna.it/argomenti/app-pronto-soccorso-romagna"
APP_HINT = (
    "`sanita-er cau list` gives places and hours. Only the mobile app "
    f"'Pronto Soccorso Romagna' is known to show the patients (Romagna only): {APP_URL}"
)

# Seen on 2026-12-28: answers a few seconds apart came from copies up to about ten minutes apart.
ROMAGNA_NOTE = (
    "AUSL Romagna does not say how old its figures are: they can be about ten minutes behind. "
    f"The app 'Pronto Soccorso Romagna' has them too: {APP_URL}"
)

NOBODY = "No patients in any state: it may be closed, or not working as a PS, rather than free."

REGION_PROVINCES = ("BO", "FC", "FE", "MO", "PC", "PR", "RA", "RE", "RN")


@dataclass(frozen=True)
class Color:
    code: str
    name: str
    target_minutes: int | None  # longest wait before a doctor takes charge (DGR 1230/2021)


COLORS = (
    Color("red", "Rosso", 0),
    Color("orange", "Arancione", 15),
    Color("azure", "Azzurro", 60),
    Color("green", "Verde", 120),
    Color("white", "Bianco", 240),
)
_BY_LETTER = dict(zip("RAZVB", COLORS, strict=True))
_BY_WORD = {c.code.upper(): c for c in COLORS}


@dataclass
class CodeStatus:
    """One colour in one department. ``None`` means the source does not say."""

    color: Color
    present: int | None = None
    waiting: int | None = None
    in_treatment: int | None = None
    in_observation: int | None = None
    average_wait: int | None = None
    longest_wait: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.color.code,
            "name": self.color.name,
            "targetMinutes": self.color.target_minutes,
            "present": self.present,
            "waiting": self.waiting,
            "inTreatment": self.in_treatment,
            "inObservation": self.in_observation,
            "averageWaitMinutes": self.average_wait,
            "longestWaitMinutes": self.longest_wait,
        }


@dataclass
class Department:
    name: str
    authority: str
    municipality: str | None
    province: str
    codes: list[CodeStatus]
    waiting: int
    present: int | None = None
    in_treatment: int | None = None
    in_observation: int | None = None
    updated_at: datetime | None = None
    stale: bool | None = None

    @property
    def deserted(self) -> bool:
        """Nobody waiting, treated or observed. Zeros do not prove the department is open."""
        return not (self.waiting or self.present or self.in_treatment or self.in_observation)

    def matches(self, text: str) -> bool:
        wanted = normalize(text)
        return wanted in normalize(self.name) or wanted in normalize(self.municipality or "")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": "ps",
            "authority": self.authority,
            "municipality": self.municipality,
            "province": self.province,
            "present": self.present,
            "waiting": self.waiting,
            "inTreatment": self.in_treatment,
            "inObservation": self.in_observation,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
            "stale": self.stale,
            "note": NOBODY if self.deserted else None,
            "codes": [c.to_dict() for c in self.codes],
        }


Place = tuple[str, str]  # municipality, province
Parser = Callable[["Source", Any, datetime], list[Department]]


@dataclass(frozen=True)
class Source:
    key: str
    title: str
    page: str
    url: str
    places: dict[str, Place]  # the identifiers the source uses for its departments
    parse: Parser
    asks_for_ids: bool
    note: str | None = None  # what to know about its figures

    @property
    def provinces(self) -> set[str]:
        return {province for _, province in self.places.values()}

    def error(self, problem: str) -> UpstreamError:
        return UpstreamError(
            f"{self.title}: {problem}",
            service=self.key,
            reason="unexpectedFormat",
            hint=f"The source may have changed. Check {self.page}",
        )


@dataclass
class Report:
    departments: list[Department] = field(default_factory=list)
    failed: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------- parsing


def _get(source: Source, value: Any, key: str, kind: type) -> Any:
    found = value.get(key) if isinstance(value, dict) else None
    if not isinstance(found, kind) or isinstance(found, bool):
        raise source.error(f"field {key!r} is missing or has changed type")
    return found


def _count(source: Source, value: Any, key: str) -> int:
    number: int = _get(source, value, key, int)
    if number < 0:
        raise source.error(f"field {key!r} is negative")
    return number


def _minutes(source: Source, value: dict[str, Any], key: str) -> int | None:
    """Like a count, but the source may state that it has none."""
    return None if key in value and value[key] is None else _count(source, value, key)


def _by_letter(source: Source, value: Any, key: str) -> dict[Color, dict[str, Any]]:
    """The entries of a colour list. A colour nobody has is simply not in the list."""
    result: dict[Color, dict[str, Any]] = {}
    for entry in _get(source, value, key, list):
        letter = _get(source, entry, "code", str)
        color = _BY_LETTER.get(letter) or Color(letter, str(entry.get("name") or letter), None)
        result[color] = entry
    return result


def _colors(*groups: Iterable[Color]) -> list[Color]:
    """The five official colours, then any other one a source used: never drop patients."""
    extra = dict.fromkeys(c for group in groups for c in group if c not in COLORS)
    return [*COLORS, *extra]


def _parse_romagna(source: Source, payload: Any, now: datetime) -> list[Department]:
    result = []
    for item in payload:
        place = source.places.get(_get(source, item, "id", str))
        if place is None:
            raise source.error("it returned a department that was not asked for")
        status = _get(source, item, "encountersStatus", dict)
        present = _by_letter(source, status, "opening")
        waiting = _by_letter(source, status, "openingWait")
        codes = []
        for color in _colors(present, waiting):
            code = CodeStatus(color, present=0, waiting=0)
            if color in present:
                code.present = _count(source, present[color], "count")
            if color in waiting:
                code.waiting = _count(source, waiting[color], "count")
                code.average_wait = _minutes(source, waiting[color], "averageTime")
                code.longest_wait = _minutes(source, waiting[color], "maximumTime")
            codes.append(code)
        result.append(
            Department(
                name=_get(source, item, "name", str),
                authority=source.key,
                municipality=place[0],
                province=place[1],
                codes=codes,
                present=sum(c.present or 0 for c in codes),
                waiting=sum(c.waiting or 0 for c in codes),
            )
        )
    return result


def _parse_ferrara(source: Source, payload: Any, now: datetime) -> list[Department]:
    result = []
    for item in payload:
        place = source.places.get(_get(source, item, "id", str))
        if place is None:
            raise source.error("it returned a department that was not asked for")
        queue, visits = _get(source, item, "attesa", dict), _get(source, item, "visita", dict)
        waiting = _by_letter(source, queue, "priorities")
        treated = _by_letter(source, visits, "priorities")
        try:
            updated = datetime.strptime(
                _get(source, item, "lastUpdate", str), "%d/%m/%Y %H:%M:%S"
            ).replace(tzinfo=ROME)
        except ValueError:
            raise source.error("unreadable update time") from None
        codes = [
            CodeStatus(
                color,
                waiting=_count(source, waiting[color], "count") if color in waiting else 0,
                in_treatment=_count(source, treated[color], "count") if color in treated else 0,
            )
            for color in _colors(waiting, treated)
        ]
        result.append(
            Department(
                name=_get(source, item, "label", str),
                authority=source.key,
                municipality=place[0],
                province=place[1],
                codes=codes,
                present=_count(source, item, "tot"),
                waiting=_count(source, queue, "tot"),
                in_treatment=_count(source, visits, "tot"),
                updated_at=updated,
                stale=now - updated > STALE_AFTER,
            )
        )
    return result


# InfoPS patient states. "ACCEPTED" (registered, not yet called) is what the CLI calls waiting.
_INFOPS_STATES = {"ACCEPTED": "waiting", "VISITING": "in_treatment", "ISTO": "in_observation"}


def _parse_bologna(source: Source, payload: Any, now: datetime) -> list[Department]:
    # `modifiedOn` is the time of the answer, not of the data: it is ignored on purpose.
    results = _get(source, payload, "results", list)
    if len(results) < _count(source, payload, "total"):
        raise source.error("the list is incomplete")
    result = []
    for item in results:
        counts: dict[str, dict[Color, int]] = {}
        for group in _get(source, item, "totals", list):
            state, codes = _get(source, group, "type", str), _get(source, group, "codes", dict)
            numbers = {
                _BY_WORD.get(word) or Color(word.lower(), word.capitalize(), None): _count(
                    source, codes, word
                )
                for word in codes
            }
            if state in _INFOPS_STATES:
                if not set(COLORS) <= set(numbers):
                    raise source.error("a colour is missing")
                # Yellow is a leftover of the old triage scale, always zero: shown only if used.
                counts[_INFOPS_STATES[state]] = {
                    c: n for c, n in numbers.items() if n or c in COLORS
                }
            elif any(numbers.values()):
                raise source.error(f"unknown patient state {state!r}")
        if "waiting" not in counts or "in_treatment" not in counts:
            raise source.error("waiting or in-treatment patients are missing")
        municipality, province = source.places.get(str(_get(source, item, "id", int)), (None, "BO"))
        result.append(
            Department(
                name=" ".join(_get(source, item, "name", str).split()),
                authority=source.key,
                municipality=municipality,
                province=province,
                codes=[
                    CodeStatus(color, **{state: n.get(color, 0) for state, n in counts.items()})
                    for color in _colors(*counts.values())
                ],
                waiting=sum(counts["waiting"].values()),
                in_treatment=sum(counts["in_treatment"].values()),
                in_observation=(
                    sum(counts["in_observation"].values()) if "in_observation" in counts else None
                ),
            )
        )
    return result


SOURCES = (
    Source(
        key="romagna",
        title="AUSL Romagna",
        page="https://www.auslromagna.it/luoghi/pronto-soccorso/tempi-di-attesa",
        url="https://www.auslromagna.it/++api++/@get-triage-data",
        places={
            "114-RA": ("Ravenna", "RA"),
            "114-FA": ("Faenza", "RA"),
            "114-LU": ("Lugo", "RA"),
            "114-FO": ("Forlì", "FC"),
            "114-CE": ("Cesena", "FC"),
            "114-RN": ("Rimini", "RN"),
            "114-RC": ("Riccione", "RN"),
        },
        parse=_parse_romagna,
        asks_for_ids=True,
        note=ROMAGNA_NOTE,
    ),
    Source(
        key="ferrara",
        title="AUSL Ferrara",
        page="https://www.ausl.fe.it/servizi-e-prestazioni/pronto-soccorso/triage",
        url="https://www.ausl.fe.it/++api++/@ps-triage",
        places={
            "cona": ("Ferrara", "FE"),
            "delta": ("Lagosanto", "FE"),
            "argenta": ("Argenta", "FE"),
            "cento": ("Cento", "FE"),
        },
        parse=_parse_ferrara,
        asks_for_ids=True,
    ),
    Source(
        key="bologna",
        title="InfoPS Bologna",
        page="https://infops.aosp.bo.it/",
        url="https://api-infops.aosp.bo.it/er/v1/stats",
        places={
            **{str(i): ("Bologna", "BO") for i in (1, 2, 3, 7, 12, 19, 20, 24, 26)},
            "4": ("Valsamoggia", "BO"),
            "5": ("Vergato", "BO"),
            "6": ("Bentivoglio", "BO"),
            "8": ("San Giovanni in Persiceto", "BO"),
            "9": ("Loiano", "BO"),
            "10": ("Alto Reno Terme", "BO"),
            "11": ("Budrio", "BO"),
        },
        parse=_parse_bologna,
        asks_for_ids=False,
    ),
)
AUTHORITIES = tuple(s.key for s in SOURCES)
COVERED_PROVINCES = frozenset().union(*(s.provinces for s in SOURCES))
COVERAGE = (
    "Only the PS of AUSL Romagna, AUSL Ferrara and the Bologna hospitals in InfoPS. No public "
    "source was found for Imola, Modena, Parma, Piacenza and Reggio Emilia, nor for any CAU "
    "(those of Romagna are in the app 'Pronto Soccorso Romagna')."
)


# ---------------------------------------------------------------------- network


class Emergency:
    """Reads the sources: exact host allowlist, no redirects, no cookies, no retries."""

    def __init__(self, now: Callable[[], datetime]) -> None:
        self._now = now

    def fetch(self, source: Source) -> Any:
        if urlparse(source.url).hostname not in ALLOWED_HOSTS:
            raise UpstreamError("Host not allowed", service=source.key, reason="hostNotAllowed")
        body = {"ps_id_list": list(source.places)} if source.asks_for_ids else None
        try:
            response = requests.request(
                "POST" if body else "GET",
                source.url,
                json=body,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                timeout=TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise NetworkError(
                f"Could not reach {source.title}: {type(exc).__name__}",
                hint=f"Retry later or open {source.page}",
                details={"service": source.key},
            ) from None
        if response.status_code != 200:
            raise UpstreamError(
                f"{source.title} answered HTTP {response.status_code}",
                service=source.key,
                http_status=response.status_code,
                hint=f"Retry later or open {source.page}",
            )
        try:
            return response.json()
        except ValueError:
            raise source.error("the answer is not JSON") from None

    def read(self, source: Source) -> tuple[list[Department], list[dict[str, Any]]]:
        """The departments of a source, and the ones it should have returned but did not."""
        payload = self.fetch(source)
        if source.asks_for_ids and not isinstance(payload, list):
            raise source.error("the answer is not a list")
        departments = source.parse(source, payload, self._now())
        if not departments:
            raise source.error("the list of departments is empty")
        if not source.asks_for_ids:
            return departments, []
        returned = {item["id"] for item in payload}
        missing = [
            {
                "authority": source.key,
                "reason": "missingDepartment",
                "message": f"{source.title} returned nothing for the PS of {municipality}",
            }
            for key, (municipality, _) in source.places.items()
            if key not in returned
        ]
        return departments, missing

    def report(self, sources: Sequence[Source]) -> Report:
        """Read every source. One that fails is listed in ``failed``; if all fail, raise."""
        report = Report()
        errors: list[SaniError] = []
        for source in sources:
            try:
                departments, missing = self.read(source)
            except SaniError as exc:
                errors.append(exc)
                report.failed.append(
                    {"authority": source.key, "reason": exc.reason, "message": exc.message}
                )
            else:
                report.departments += departments
                report.failed += missing
        if errors and len(errors) == len(sources):
            if len(errors) == 1:
                raise errors[0]
            failure = UpstreamError("No source could be read", service="emergency")
            failure.details["failed"] = report.failed
            raise failure
        return report


def select_sources(authorities: Sequence[str], provinces: Sequence[str]) -> list[Source]:
    """The sources worth asking. Asking only for places nobody publishes is an error."""
    outside = [p for p in provinces if p not in REGION_PROVINCES]
    if outside:
        raise ValidationError(
            f"Not a province of Emilia-Romagna: {', '.join(outside)}",
            hint=f"Use one of {', '.join(REGION_PROVINCES)}.",
        )
    if provinces and not COVERED_PROVINCES & set(provinces):
        raise ValidationError(
            f"No public source was found for {', '.join(provinces)}",
            hint=COVERAGE,
            reason="noPublicSource",
        )
    chosen = [
        s
        for s in SOURCES
        if (not authorities or s.key in authorities)
        and (not provinces or s.provinces & set(provinces))
    ]
    if not chosen:
        raise ValidationError("The chosen authorities have no PS in the chosen provinces")
    return chosen
