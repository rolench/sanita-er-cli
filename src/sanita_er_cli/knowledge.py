"""Static reference facts: priority classes, contact channels, rights and where they come from.

Everything here is public information, with its sources. It is
informational and not legal advice.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Priority:
    code: str
    name: str
    max_days_visit: int | None
    max_days_instrumental: int | None
    note: str

    def max_days(self, kind: str | None) -> int | None:
        """Waiting target in days, or None when it is unknown or depends on the kind of service."""
        if self.max_days_visit == self.max_days_instrumental:
            return self.max_days_visit
        if kind == "visit":
            return self.max_days_visit
        if kind == "instrumental":
            return self.max_days_instrumental
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "class": self.code,
            "name": self.name,
            "maxDaysVisit": self.max_days_visit,
            "maxDaysInstrumental": self.max_days_instrumental,
            "note": self.note,
        }


# First-access priority classes of the regional waiting-list plan.
PRIORITIES: dict[str, Priority] = {
    "U": Priority("U", "Urgente", None, None, "Urgent: not bookable through the regular channels."),
    "B": Priority("B", "Breve", 10, 10, "Within 10 days."),
    "D": Priority(
        "D",
        "Differibile",
        30,
        60,
        "Within 30 days for visits, 60 days for instrumental exams.",
    ),
    "P": Priority("P", "Programmata", 120, 120, "Within 120 days."),
}

CHANNELS: list[dict[str, str]] = [
    {
        "name": "Regional toll-free number (CUP)",
        "contact": "800 033 033",
        "when": "Services that CUPWeb reports as not bookable online are usually booked by phone.",
    },
    {
        "name": "AUSL Romagna: open agendas",
        "contact": "agendeaperte@auslromagna.it",
        "when": "When the booking system reports closed agendas for AUSL Romagna.",
    },
    {
        "name": "Waiting lists (preliste)",
        "contact": "CUPWeb > Consulta PRELISTE",
        "when": "When the service offers it: an official callback instead of polling.",
    },
]

RIGHTS: list[str] = [
    "Regional policy aims at 'always open' agendas: a closed or 'not bookable online' agenda "
    "is a capacity problem, not a user error.",
    "If the service cannot be delivered within the maximum waiting time of its priority "
    "class, the health authority must activate a 'percorso di tutela' (guarantee path).",
    "Since Law 107/2024, class B and D prescriptions booked beyond the class limit plus 10 "
    "days of tolerance are downgraded or guaranteed. You can formally ask for the path.",
    "Online booking is mostly available for first accesses; follow-up visits are often phone-only.",
]

SOURCES: list[dict[str, str]] = [
    {
        "topic": "Regional strategy, 'always open' agendas (DGR TDA 2024, BUR n. 126)",
        "url": (
            "https://bur.regione.emilia-romagna.it/area-bollettini/n-126-del-26-04-2024-parte-seconda/"
            "interventi-straordinari-e-linee-di-indirizzo-per-la-riorganizzazione-dellassistenza-"
            "specialistica-per-il-contenimento-dei-tempi-dattesa-prima-fase-attuativa/"
            "strategie-regionali-per-il-gov-2024-04-17-1713345935/"
            "@@download/file/Allegato%201%20DGR%20TDA.pdf"
        ),
    },
    {
        "topic": "Waiting-list governance and priority classes (PRGLA 2019 guidelines)",
        "url": (
            "https://salute.regione.emilia-romagna.it/siseps/sanita/asa/files/"
            "2019-07-indicazioni-operative-prgla.pdf/@@download/file/"
            "2019-07%20Indicazioni%20operative%20PRGLA.pdf"
        ),
    },
    {
        "topic": "Guarantee path and Law 107/2024 (QuotidianoSanita)",
        "url": "https://www.quotidianosanita.it/?p=82460",
    },
    {
        "topic": "Booking and cancelling, closed agendas (AUSL Romagna)",
        "url": "https://www.auslromagna.it/servizi/prenotare-disdire",
    },
    {
        "topic": "Regional waiting-time portal, weekly statistics (TdaER)",
        "url": "https://www.tdaer.it/",
    },
]

DISCLAIMER = "Informational only, not legal or medical advice."

_PRIORITY_RE = re.compile(r"(?P<n>\d+)\s*-\s*(?P<code>[UBDP])\b\s*(?:\((?P<label>[^)]*)\))?", re.I)


def parse_priority(text: str) -> dict[str, Any]:
    """``1-D (entro 30/60gg)`` as shown by CUPWeb, split into class and days."""
    match = _PRIORITY_RE.search(text)
    if not match:
        return {"raw": text, "class": None, "days": []}
    label = match.group("label") or ""
    return {
        "raw": text,
        "class": match.group("code").upper(),
        "days": [int(d) for d in re.findall(r"\d+", label)],
    }
