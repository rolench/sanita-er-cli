"""``sanita-er bookings`` and ``sanita-er waitlists``: booked and queued (experimental)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from sanita_er_cli.commands._common import (
    dump_html,
    limit_option,
    pass_app,
    profile_option,
    save_html_option,
)
from sanita_er_cli.context import AppContext
from sanita_er_cli.output import Column, col

PAGES = {
    "bookings": "listaprenotazioni.htm",
    "history": "listaprenotazionipassate.htm",
    "waitlists": "elencoPreliste.htm",
}


def _columns(rows: list[dict[str, Any]]) -> list[Column]:
    """One column per key seen in the rows: the headers are the page's own."""
    keys: list[str] = []
    for row in rows:
        for key in row:
            if key not in keys:
                keys.append(key)
    return [col(key, key, 40) for key in keys]


def _show(
    app: AppContext,
    kind: str,
    as_profile: str | None,
    limit: int,
    save_html: Path | None,
) -> None:
    with app.session(as_profile) as cupweb:
        rows, raw = cupweb.listing(PAGES[kind])
        acting_as = cupweb.profile
    dump_html(save_html, raw)
    shown = rows[:limit]
    extra: dict[str, Any] = {"count": len(rows), "actingAs": acting_as, "source": "cupweb.it"}
    if not rows:
        extra["note"] = (
            "No rows found: there may be none, or the page layout changed (--save-html)."
        )
    app.printer.items(shown, _columns(shown), kind=kind, extra=extra, more=len(rows) > len(shown))


@click.group("bookings")
def bookings_group() -> None:
    """Appointments already booked, and the past ones. Experimental: columns come from the page."""


@bookings_group.command("list")
@profile_option
@limit_option(50)
@save_html_option
@pass_app
def bookings_list(
    app: AppContext, as_profile: str | None, limit: int, save_html: Path | None
) -> None:
    """Upcoming appointments (listaprenotazioni)."""
    _show(app, "bookings", as_profile, limit, save_html)


@bookings_group.command("history")
@profile_option
@limit_option(50)
@save_html_option
@pass_app
def bookings_history(
    app: AppContext, as_profile: str | None, limit: int, save_html: Path | None
) -> None:
    """Past appointments (listaprenotazionipassate)."""
    _show(app, "history", as_profile, limit, save_html)


@click.group("waitlists")
def waitlists_group() -> None:
    """Official waiting lists (preliste). Experimental: columns come from the page."""


@waitlists_group.command("list")
@profile_option
@limit_option(50)
@save_html_option
@pass_app
def waitlists_list(
    app: AppContext, as_profile: str | None, limit: int, save_html: Path | None
) -> None:
    """Waiting lists you are on: where offered, the official alternative to polling."""
    _show(app, "waitlists", as_profile, limit, save_html)


COMMANDS = [bookings_group, waitlists_group]
