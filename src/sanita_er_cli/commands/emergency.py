"""``sanita-er emergency``: who is waiting in the emergency departments (PS). No login needed."""

from __future__ import annotations

from typing import Any

import click

from sanita_er_cli import emergency, validation
from sanita_er_cli.commands._common import limit_option, pass_app
from sanita_er_cli.context import AppContext
from sanita_er_cli.errors import ValidationError
from sanita_er_cli.output import col, info

# One letter per colour, as the authorities do: a row must fit in a terminal.
LETTERS = dict(zip("RAZVB", emergency.COLORS, strict=True))
DEPARTMENTS = [
    col("prov", "province"),
    col("department", "shortName", 60),
    col("waiting", "waiting"),
    *(col(letter, f"waitingByCode.{color.code}") for letter, color in LETTERS.items()),
    col("in treatment", "inTreatment"),
    col("updated", "updatedTime"),
    col("stale", "stale"),
]
LEGEND = "Waiting, by code: " + ", ".join(f"{k} {c.name.lower()}" for k, c in LETTERS.items())
CODES = [
    col("code", "name"),
    col("waiting", "waiting"),
    col("avg wait min", "averageWaitMinutes"),
    col("longest min", "longestWaitMinutes"),
    col("in treatment", "inTreatment"),
    col("observation", "inObservation"),
    col("present", "present"),
    col("target min", "targetMinutes"),
]

authority_choice = click.option(
    "-a",
    "--authority",
    "authorities",
    multiple=True,
    type=click.Choice(emergency.AUTHORITIES, case_sensitive=False),
    help="Only this publisher (repeatable). Default: all.",
)


@click.group("emergency")
def group() -> None:
    """Emergency departments (Pronto Soccorso): patients waiting now, by colour code.

    In an emergency do not look here: call 112 or 118.

    Figures are indicative and say nothing certain about your own wait: the most serious cases go
    first. Only AUSL Romagna, AUSL Ferrara and Bologna (InfoPS) publish them; average waits exist
    only for Romagna. No public source was found for the CAU:
    `sanita-er cau list` gives their places and hours.
    """


def _tell(app: AppContext, failed: list[dict[str, Any]], *notes: str) -> None:
    """What the JSON object says next to the data, for the formats that have no room for it."""
    if app.printer.fmt == "json":
        return
    for failure in failed:
        info(f"warning: {failure['message']}")
    for note in notes:
        info(note)


@group.command("list")
@click.option(
    "--type",
    "kind",
    type=click.Choice(["ps", "cau"]),
    default="ps",
    show_default=True,
    help="Kind of facility. `cau` only explains why there is no data.",
)
@click.option(
    "-p", "--province", "provinces", multiple=True, metavar="XX", help="Province code (repeatable)."
)
@authority_choice
@click.option("--name", default=None, metavar="TEXT", help="Part of the name or municipality.")
@click.option(
    "--sort",
    type=click.Choice(["place", "waiting"]),
    default="place",
    show_default=True,
    help="By province and municipality, or fewest people waiting first (nobody at all: last).",
)
@limit_option(50)
@pass_app
def list_departments(
    app: AppContext,
    kind: str,
    provinces: tuple[str, ...],
    authorities: tuple[str, ...],
    name: str | None,
    sort: str,
    limit: int,
) -> None:
    """Patients waiting in each PS: indicative figures. In an emergency call 112 or 118."""
    if kind == "cau":
        raise ValidationError(
            "No public source was found for the patients in the CAU",
            hint=emergency.APP_HINT,
            reason="noPublicSource",
        )
    wanted = validation.provinces(provinces)
    text = validation.free_text(name, what="name") if name is not None else None
    sources = emergency.select_sources(authorities, wanted)
    report = emergency.Emergency(app.now).report(sources)
    found = [
        d
        for d in report.departments
        if (not wanted or d.province in wanted) and (text is None or d.matches(text))
    ]
    found.sort(key=lambda d: (d.province, d.municipality or "", d.name))
    if sort == "waiting":
        found.sort(key=lambda d: (d.deserted, d.waiting))
    items = [d.to_dict() for d in found[:limit]]
    if app.printer.fmt == "table" and not app.printer.fields:
        for item, department in zip(items, found, strict=False):
            item["shortName"] = department.name.removeprefix("Pronto Soccorso ")
            item["waitingByCode"] = {c["code"]: c["waiting"] for c in item["codes"]}
            if department.updated_at:
                item["updatedTime"] = f"{department.updated_at:%d/%m %H:%M}"
        info(LEGEND + ". Blank: not published. Zero everywhere: maybe closed, not free.")
    not_covered = [p for p in wanted if p not in emergency.COVERED_PROVINCES]
    extra = {
        "retrievedAt": app.now().isoformat(timespec="seconds"),
        "failed": report.failed,
        "provincesWithoutSource": not_covered,
        "sources": [
            {"authority": s.key, "name": s.title, "url": s.page, "note": s.note} for s in sources
        ],
        "coverage": emergency.COVERAGE,
        "notice": emergency.NOTICE,
    }
    app.printer.items(
        items,
        DEPARTMENTS,
        kind="departments",
        extra=extra if app.printer.fmt == "json" else None,
        more=len(found) > limit,
    )
    notes = [f"No public source was found for {', '.join(not_covered)}."] if not_covered else []
    notes += [s.note for s in sources if s.note]
    credits = ", ".join(s.title for s in sources)
    _tell(app, report.failed, *notes, emergency.COVERAGE, f"Source: {credits}.", emergency.NOTICE)


@group.command("show")
@click.argument("name")
@authority_choice
@pass_app
def show(app: AppContext, name: str, authorities: tuple[str, ...]) -> None:
    """One PS in detail, colour by colour. NAME is part of its name or municipality.

    Indicative figures. In an emergency call 112 or 118.

    Average and longest wait exist only for Romagna. They appear to be the minutes already waited by
    the people still in the queue, although the site calls them an average of the last 24 hours.
    """
    text = validation.free_text(name, what="name")
    sources = emergency.select_sources(authorities, [])
    report = emergency.Emergency(app.now).report(sources)
    found = [d for d in report.departments if d.matches(text)]
    if len(found) != 1:
        unread = "; ".join(f["message"] for f in report.failed)
        names = "; ".join(d.name for d in found)
        raise ValidationError(
            f"{len(found) or 'No'} departments match {text!r}"
            + (f" (not everything could be read: {unread})" if unread else ""),
            hint=f"Be more specific: {names}" if found else emergency.COVERAGE,
            reason="ambiguousName" if found else "notFound",
        )
    department = found[0]
    source = next(s for s in sources if s.key == department.authority)
    data = department.to_dict()
    if app.printer.fmt == "table" and not app.printer.fields:
        info(f"{department.name} ({department.municipality}, {department.province})")
        app.printer.items(data["codes"], CODES)
        if department.deserted:
            info(emergency.NOBODY)
        if department.updated_at:
            old = " - OLD DATA" if department.stale else ""
            info(f"Updated by the source at {department.updated_at:%Y-%m-%d %H:%M}{old}")
    else:
        app.printer.item(
            {
                **data,
                "retrievedAt": app.now().isoformat(timespec="seconds"),
                "failed": report.failed,
                "source": {"name": source.title, "url": source.page, "note": source.note},
                "notice": emergency.NOTICE,
            }
        )
    notes = [source.note] if source.note else []
    _tell(app, report.failed, *notes, f"Source: {source.title}, {source.page}", emergency.NOTICE)


COMMANDS = [group]
