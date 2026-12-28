"""``sanita-er cau``: the centres for minor urgent problems, open now and nearest. No login."""

from __future__ import annotations

import click

from sanita_er_cli import cau, emergency, validation
from sanita_er_cli.commands._common import pass_app
from sanita_er_cli.context import AppContext
from sanita_er_cli.errors import ValidationError
from sanita_er_cli.output import col, info

COLUMNS = [
    col("prov", "province"),
    col("municipality", "municipality", 28),
    col("type", "type"),
    col("state", "state"),
    col("until", "acceptsUntil"),
    col("km", "distanceKm"),
    col("address", "address", 40),
    col("hours", "hoursLine", 60),
]


@click.group("cau")
def group() -> None:
    """CAU, the centres for minor urgent problems: where, when, which is nearest.

    In an emergency do not look here: call 112 or 118.
    """


@group.command("list")
@click.option(
    "-p", "--province", "provinces", multiple=True, metavar="XX", help="Province code (repeatable)."
)
@click.option(
    "--near",
    default=None,
    metavar="PLACE",
    help="Nearest first: a municipality of the region, or LAT,LON. It is not sent anywhere.",
)
@click.option("--open", "only_open", is_flag=True, help="Only those surely open now.")
@click.option("--name", default=None, metavar="TEXT", help="Part of the municipality.")
@click.option(
    "--limit",
    type=click.IntRange(1, 100),
    default=None,
    help="Most rows to show. Default: 5 with --near, otherwise 50.",
)
@pass_app
def list_centres(
    app: AppContext,
    provinces: tuple[str, ...],
    near: str | None,
    only_open: bool,
    name: str | None,
    limit: int | None,
) -> None:
    """The CAU, with address, hours and whether they are open now.

    `state` is `unknown` when the published hours are not clear: read `hours`. `acceptsUntil` is
    when new patients stop being taken, if there is such a time. Distances are straight lines
    between town centres. Waits are not on the web. Type `aft` marks the surgeries of family doctors
    that the region lists together with the CAU.
    """
    wanted = validation.provinces(provinces)
    outside = [p for p in wanted if p not in emergency.REGION_PROVINCES]
    if outside:
        raise ValidationError(
            f"Not a province of Emilia-Romagna: {', '.join(outside)}",
            hint=f"Use one of {', '.join(emergency.REGION_PROVINCES)}.",
        )
    place = cau.find_place(validation.free_text(near, what="place")) if near is not None else None
    report = cau.Guide(app.now).report(
        provinces=wanted,
        near=place,
        name=validation.free_text(name, what="name") if name is not None else None,
        only_open=only_open,
        limit=limit or (5 if place else 50),
    )
    items = [c.to_dict() for c in report.centres]
    as_json = app.printer.fmt == "json"
    if app.printer.fmt == "table" and not app.printer.fields:
        for item in items:
            item["hoursLine"] = (item["hours"] or "").replace("\n", " / ")
    extra = {
        "retrievedAt": app.now().isoformat(timespec="seconds"),
        "near": {"name": place.name, "province": place.province or None} if place else None,
        "failed": report.failed,
        "source": {"name": "Regione Emilia-Romagna, Guida ai servizi", "url": cau.LIST_URL},
        "notice": cau.NOTICE,
    }
    app.printer.items(
        items, COLUMNS, kind="centres", extra=extra if as_json else None, more=report.more
    )
    if not as_json:
        for failure in report.failed:
            info(f"warning: {failure['municipality']}: {failure['message']}")
        info(f"Source: Regione Emilia-Romagna, {cau.LIST_URL}")
        info(cau.NOTICE)


@group.command("when")
@pass_app
def when(app: AppContext) -> None:
    """When to choose a CAU, and when to call 112 instead: the region's examples, not a triage."""
    if app.printer.fmt == "table" and not app.printer.fields:
        rows = [{"go": "112", "example": e} for e in cau.WHEN_112]
        rows += [{"go": "CAU", "example": e} for e in cau.WHEN_CAU]
        app.printer.items(rows, [col("where", "go"), col("example", "example", 60)])
        info(cau.WHEN_ADVICE)
        info(f"Source: Regione Emilia-Romagna, {cau.WHEN_SOURCES[0]}")
        return
    app.printer.item(
        {
            "call112For": list(cau.WHEN_112),
            "cauFor": list(cau.WHEN_CAU),
            "access": "No appointment: people are seen in order of arrival. Bring the health card.",
            "advice": cau.WHEN_ADVICE,
            "source": {"name": "Regione Emilia-Romagna", "urls": list(cau.WHEN_SOURCES)},
        }
    )


COMMANDS = [group]
