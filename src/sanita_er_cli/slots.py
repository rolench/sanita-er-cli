"""Parser of the CUPWeb pages that list the first available slots for a prescription.

The page is step 2 of 4 of the booking wizard ("Lista delle prime disponibilità"). Each row is a
facility with its first free date. The cell of the delivering unit carries the full address in
its ``title`` attribute, ending with the municipality and the province: that is what makes the
area filters precise.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sanita_er_cli import htmlutil, knowledge, validation
from sanita_er_cli.errors import ValidationError

# Where the person books. There is no address for a single slot: CUPWeb keeps the choice in the
# session of the browser, so the link opens the start of the booking.
BOOKING_URL = "https://www.cupweb.it/cup_web_regionale/startCWR.htm?contratto=SSN"

CLOSED_MARKER = "non sono prenotabili on line"
ELSEWHERE_MARKER = "non sono prenotabili nella tua azienda di assistenza"
EMPTY_MARKERS = ("nessuna disponibilita", "nessun appuntamento disponibile")
_STEP_RE = re.compile(r"Passo\s*(\d+)\s*/\s*(\d+)", re.I)
_DATE_RE = re.compile(r"(\d{2})/(\d{2})/(\d{4})")

STATE_OPEN = "open"
STATE_EMPTY = "empty"
STATE_ELSEWHERE = "elsewhere"  # not bookable in the person's own authority
STATE_CLOSED = "closed"
STATE_UNKNOWN = "unknown"


@dataclass(frozen=True)
class Slot:
    facility: str
    unit: str
    on: date
    address: str | None
    municipality: str | None
    province: str | None
    services: str

    def to_dict(self, today: date, priority_days: int | None = None) -> dict[str, Any]:
        days = (self.on - today).days
        item: dict[str, Any] = {
            "facility": self.facility,
            "unit": self.unit,
            "date": self.on.isoformat(),
            "daysFromToday": days,
            "municipality": self.municipality,
            "province": self.province,
            "address": self.address,
            "services": self.services,
        }
        if priority_days is not None:
            item["withinTarget"] = days <= priority_days
        return item


@dataclass
class Recipe:
    nre: str | None = None
    issued_on: date | None = None
    company: str | None = None
    priority: dict[str, Any] = field(
        default_factory=lambda: {"raw": None, "class": None, "days": []}
    )
    services: list[str] = field(default_factory=list)
    # Sensitive details, only shown on request.
    doctor: str | None = None
    exemption: str | None = None
    diagnostic_question: str | None = None


@dataclass
class SlotsPage:
    state: str
    step: tuple[int, int] | None
    recipe: Recipe
    slots: list[Slot]


def split_address(title: str) -> tuple[str | None, str | None]:
    """Municipality and province from ``"... - CASTELFRANCO EMILIA - MO"`` style titles."""
    tokens = [t.strip(" -|") for t in re.split(r"\s-\s", title)]
    tokens = [t for t in tokens if t]
    if len(tokens) < 2 or not re.fullmatch(r"[A-Z]{2}", tokens[-1]):
        return None, None
    return tokens[-2].title(), tokens[-1]


def _parse_date(text: str) -> date | None:
    match = _DATE_RE.search(text)
    if not match:
        return None
    try:
        return datetime(int(match.group(3)), int(match.group(2)), int(match.group(1))).date()
    except ValueError:
        return None


def _labelled_values(root: htmlutil.Node) -> dict[str, str]:
    """``label: value`` pairs of the detail tables (cells with class ``desc`` are labels)."""
    values: dict[str, str] = {}
    for table in root.find_all("table", class_="tbServ"):
        for row in table.find_all("tr"):
            cells = [c for c in row.children if isinstance(c, htmlutil.Node)]
            for i, cell in enumerate(cells[:-1]):
                if "desc" in cell.classes and cell.text():
                    if "visibility:hidden" in cell.get("style").replace(" ", ""):
                        continue
                    label = validation.normalize(cell.text())
                    values.setdefault(label, cells[i + 1].text())
    return values


def _parse_recipe(root: htmlutil.Node) -> Recipe:
    values = _labelled_values(root)
    recipe = Recipe(
        nre=values.get("codice ricetta") or None,
        issued_on=_parse_date(values.get("data ricetta", "")),
        company=values.get("azienda") or None,
        doctor=values.get("medico") or None,
        exemption=values.get("esenzione") or None,
        diagnostic_question=values.get("quesito diagnostico") or None,
    )
    if values.get("priorita"):
        recipe.priority = knowledge.parse_priority(values["priorita"])
    for table in root.find_all("table", class_="tbElenco"):
        if "prestazioni prenotabili" in validation.normalize(table.get("summary")):
            recipe.services = [td.text() for td in table.find_all("td") if td.text()]
    return recipe


def _is_results(table: htmlutil.Node) -> bool:
    if "risultati" in validation.normalize(table.get("summary")):
        return True
    return any(
        i.get("name").startswith("listaPrimeDisponibilitaWeb") for i in table.find_all("input")
    )


def _parse_slots(root: htmlutil.Node) -> list[Slot] | None:
    """The slots, or None when the page has no results table at all."""
    table = next((t for t in root.find_all("table", class_="tbElenco") if _is_results(t)), None)
    if table is None:
        return None
    slots: list[Slot] = []
    for row in table.find_all("tr"):
        cells = [c for c in row.children if isinstance(c, htmlutil.Node) and c.tag == "td"]
        if len(cells) < 4:
            continue
        on = _parse_date(cells[3].text())
        if on is None:
            continue
        address = cells[2].get("title") or None
        municipality, province = split_address(address) if address else (None, None)
        slots.append(
            Slot(
                facility=cells[1].text(),
                unit=cells[2].text(),
                on=on,
                address=address,
                municipality=municipality,
                province=province,
                services=_services_label(cells[4].text() if len(cells) > 4 else ""),
            )
        )
    return slots


def _services_label(text: str) -> str:
    return "all" if validation.normalize(text) == "tutte le prestazioni" else text


def parse_slots_page(html: str) -> SlotsPage:
    root = htmlutil.parse(html)
    text = validation.normalize(root.text())
    step_match = _STEP_RE.search(root.text())
    step = (int(step_match.group(1)), int(step_match.group(2))) if step_match else None
    recipe = _parse_recipe(root)
    slots = _parse_slots(root)
    if slots:
        return SlotsPage(STATE_OPEN, step, recipe, slots)
    if CLOSED_MARKER in text:  # the page may also carry an empty results table
        return SlotsPage(STATE_CLOSED, step, recipe, [])
    if ELSEWHERE_MARKER in text:
        return SlotsPage(STATE_ELSEWHERE, step, recipe, [])
    if slots is not None:
        return SlotsPage(STATE_EMPTY, step, recipe, [])
    if any(marker in text for marker in EMPTY_MARKERS):
        return SlotsPage(STATE_EMPTY, step, recipe, [])
    return SlotsPage(STATE_UNKNOWN, step, recipe, [])


@dataclass(frozen=True)
class SlotFilter:
    """Which slots count: area (provinces or municipalities), facility text, dates, priority."""

    provinces: tuple[str, ...] = ()
    municipalities: tuple[str, ...] = ()
    facilities: tuple[str, ...] = ()
    before: date | None = None
    within_target: bool = False
    kind: str | None = None

    def target_days(self, recipe: Recipe) -> int | None:
        """The waiting target in days for the prescription's priority, when ``within_target``."""
        if not self.within_target:
            return None
        code = recipe.priority.get("class")
        priority = knowledge.PRIORITIES.get(str(code)) if code else None
        days = priority.max_days(self.kind) if priority else None
        if days is None and len(recipe.priority.get("days", [])) == 1:
            days = recipe.priority["days"][0]
        if days is None:
            raise ValidationError(
                "The waiting target of this prescription is not a single number",
                hint="Pass --kind visit or --kind instrumental, or leave out --within-target.",
                reason="ambiguousTarget",
            )
        return days

    def matches(self, slot: Slot, today: date, target_days: int | None = None) -> bool:
        if (self.provinces or self.municipalities) and not self._in_area(slot):
            return False
        if self.facilities:
            haystack = validation.normalize(f"{slot.facility} {slot.unit}")
            if not any(validation.normalize(f) in haystack for f in self.facilities):
                return False
        if self.before is not None and slot.on > self.before:
            return False
        return target_days is None or (slot.on - today).days <= target_days

    def _in_area(self, slot: Slot) -> bool:
        if slot.province and slot.province in self.provinces:
            return True
        municipality = validation.normalize(slot.municipality or "")
        return bool(municipality) and any(
            validation.normalize(m) in municipality for m in self.municipalities
        )

    def apply(self, page: SlotsPage, today: date) -> list[Slot]:
        target = self.target_days(page.recipe)
        return [s for s in page.slots if self.matches(s, today, target)]
