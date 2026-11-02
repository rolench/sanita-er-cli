"""``sanita-er slots``: which facilities have a free slot for a prescription, and when."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from sanita_er_cli import knowledge, slots, validation, views
from sanita_er_cli.commands._common import (
    build_filter,
    describe_filter,
    dump_html,
    filter_options,
    limit_option,
    pass_app,
    profile_option,
    save_html_option,
)
from sanita_er_cli.context import AppContext
from sanita_er_cli.output import info


def recipe_view(recipe: slots.Recipe, *, full: bool) -> dict[str, Any]:
    """The prescription as shown to the user. Doctor, exemption and diagnosis only on request."""
    view: dict[str, Any] = {
        "nre": recipe.nre,
        "issuedOn": recipe.issued_on.isoformat() if recipe.issued_on else None,
        "company": recipe.company,
        "priority": recipe.priority,
        "services": recipe.services,
    }
    if full:
        view["doctor"] = recipe.doctor
        view["exemption"] = recipe.exemption
        view["diagnosticQuestion"] = recipe.diagnostic_question
    return view


def closed_hint() -> str:
    phone = knowledge.CHANNELS[0]["contact"]
    return f"Not bookable online: usually booked by phone ({phone}). See `sanita-er info channels`."


@click.command("slots")
@click.argument("nre")
@profile_option
@filter_options
@click.option("--sort", type=click.Choice(["date", "facility"]), default="date", show_default=True)
@click.option("--full", is_flag=True, help="Also show doctor, exemption and diagnostic question.")
@limit_option(30)
@save_html_option
@pass_app
def command(
    app: AppContext,
    nre: str,
    as_profile: str | None,
    provinces: tuple[str, ...],
    municipalities: tuple[str, ...],
    facilities: tuple[str, ...],
    before: str | None,
    within_target: bool,
    kind: str | None,
    sort: str,
    full: bool,
    limit: int,
    save_html: Path | None,
) -> None:
    """First free slot of every facility for the prescription NRE (read-only).

    The area filters use the address CUPWeb publishes for each unit, so `--province MO`
    means the province of Modena and not a name that merely contains "Modena".

    \b
    If CUPWeb says the service is not bookable online, `bookableOnline` is false and the
    phone and e-mail channels are listed: there is nothing to poll.
    """
    code = validation.nre(nre)
    slot_filter = build_filter(
        app, provinces, municipalities, facilities, before, within_target, kind
    )
    with app.session(as_profile) as cupweb:
        page, raw = cupweb.slots(code)
        acting_as = cupweb.profile
    dump_html(save_html, raw)

    today = app.today()
    target = slot_filter.target_days(page.recipe)
    matching = slot_filter.apply(page, today)
    key = (lambda s: (s.on, s.facility)) if sort == "date" else (lambda s: (s.facility, s.on))
    shown = sorted(matching, key=key)[:limit]
    items = [s.to_dict(today, target) for s in shown]
    extra: dict[str, Any] = {
        "state": page.state,
        "bookableOnline": page.state in {slots.STATE_OPEN, slots.STATE_EMPTY},
        "recipe": recipe_view(page.recipe, full=full),
        "total": len(page.slots),
        "count": len(matching),
        "filters": describe_filter(slot_filter),
        "actingAs": acting_as,
        "fetchedAt": app.now().isoformat(timespec="seconds"),
        "source": "cupweb.it",
    }
    if target is not None:
        extra["targetDays"] = target
    if page.state == slots.STATE_CLOSED:
        extra["hint"] = closed_hint()
        extra["channels"] = knowledge.CHANNELS
    elif page.state == slots.STATE_UNKNOWN:
        extra["hint"] = "CUPWeb answered with a page the CLI does not recognise: use --save-html."
    app.printer.items(
        items,
        views.SLOTS_TARGET if target is not None else views.SLOTS,
        kind="slots",
        extra=extra,
        more=len(matching) > len(shown),
    )
    if page.state == slots.STATE_CLOSED:
        info(closed_hint())
    elif page.state == slots.STATE_OPEN and not matching:
        info(f"{len(page.slots)} slots exist but none matches the filters.")


COMMANDS = [command]
