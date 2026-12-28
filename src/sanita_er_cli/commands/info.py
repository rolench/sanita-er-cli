"""``sanita-er info``: priority classes, contact channels, rights and sources. No login needed."""

from __future__ import annotations

from datetime import timedelta

import click

from sanita_er_cli import knowledge, validation, views
from sanita_er_cli.commands._common import pass_app
from sanita_er_cli.context import AppContext
from sanita_er_cli.errors import ValidationError


@click.group("info")
def group() -> None:
    """Reference facts about waiting-time classes and where to turn. Not legal advice."""


@group.command("priorities")
@pass_app
def priorities(app: AppContext) -> None:
    """The priority classes (U, B, D, P) and their maximum waiting times."""
    items = [p.to_dict() for p in knowledge.PRIORITIES.values()]
    app.printer.items(
        items, views.PRIORITIES, kind="priorities", extra={"disclaimer": knowledge.DISCLAIMER}
    )


@group.command("channels")
@pass_app
def channels(app: AppContext) -> None:
    """Where to go when a service is not bookable online or the agendas are closed."""
    app.printer.items(
        knowledge.CHANNELS,
        views.CHANNELS,
        kind="channels",
        extra={"disclaimer": knowledge.DISCLAIMER},
    )


@group.command("rights")
@pass_app
def rights(app: AppContext) -> None:
    """The waiting-time guarantee path (percorso di tutela), in short."""
    app.printer.item(
        {
            "summary": knowledge.RIGHTS,
            "sources": knowledge.SOURCES,
            "disclaimer": knowledge.DISCLAIMER,
        }
    )


@group.command("deadline")
@click.argument("priority", type=click.Choice(sorted(knowledge.PRIORITIES), case_sensitive=False))
@click.option("--kind", type=click.Choice(["visit", "instrumental"]), default=None)
@click.option("--from", "start", default="today", show_default=True, metavar="DATE")
@pass_app
def deadline(app: AppContext, priority: str, kind: str | None, start: str) -> None:
    """The latest date for a priority class, counted from the day you ask to book."""
    cls = knowledge.PRIORITIES[priority.upper()]
    days = cls.max_days(kind)
    if days is None:
        raise ValidationError(
            f"Class {cls.code} has no single waiting target",
            hint="Class U is urgent; for class D pass --kind visit or --kind instrumental.",
        )
    day = validation.parse_date(start, app.today())
    app.printer.item(
        {
            "class": cls.code,
            "kind": kind,
            "from": day.isoformat(),
            "maxDays": days,
            "deadline": (day + timedelta(days=days)).isoformat(),
            "disclaimer": knowledge.DISCLAIMER,
        }
    )


COMMANDS = [group]
