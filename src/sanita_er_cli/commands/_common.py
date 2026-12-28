"""Option decorators and helpers shared by command modules."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

import click

from sanita_er_cli import validation
from sanita_er_cli.context import AppContext
from sanita_er_cli.http import Page
from sanita_er_cli.output import info
from sanita_er_cli.slots import SlotFilter

F = TypeVar("F", bound=Callable[..., Any])

pass_app = click.make_pass_decorator(AppContext)


def profile_option(fn: F) -> F:
    return click.option(
        "--as",
        "as_profile",
        metavar="NAME",
        default=None,
        help="Act for someone who delegated you: their name (see `delegations list`) or `self`.",
    )(fn)


def authority_option(default: str | None) -> Callable[[F], F]:
    """``--authority``, repeatable. ``default=None`` makes it mandatory."""

    def decorator(fn: F) -> F:
        return click.option(
            "-a",
            "--authority",
            "authorities",
            multiple=True,
            metavar="NAME",
            required=default is None,
            default=(default,) if default else None,
            help="Health authority (AUSL): romagna, bologna... or all (repeatable)."
            + (f"  [default: {default}]" if default else ""),
        )(fn)

    return decorator


def save_html_option(fn: F) -> F:
    return click.option(
        "--save-html",
        "save_html",
        type=click.Path(dir_okay=False, path_type=Path),
        default=None,
        help="Write the raw page to FILE, to debug a parser. It contains personal data.",
    )(fn)


def limit_option(default: int) -> Callable[[F], F]:
    def decorator(fn: F) -> F:
        return click.option(
            "-n",
            "--limit",
            type=click.IntRange(min=1),
            default=default,
            show_default=True,
            help="Maximum number of results.",
        )(fn)

    return decorator


def dump_html(path: Path | None, page: Page) -> None:
    """Save the page for debugging and warn that it holds personal data."""
    if path is None:
        return
    path.write_text(page.text, encoding="utf-8")
    info(f"Saved the raw page to {path}. It contains personal data: do not share it as is.")


def filter_options(fn: F) -> F:
    """The options that say which slots count, shared by ``slots`` and ``watch``."""
    options = [
        click.option(
            "-p",
            "--province",
            "provinces",
            multiple=True,
            metavar="XX",
            help="Province code, e.g. MO (repeatable). Default: defaults.provinces in the config.",
        ),
        click.option(
            "-m",
            "--municipality",
            "municipalities",
            multiple=True,
            metavar="NAME",
            help="Municipality name, accent-insensitive (repeatable). Adds to --province.",
        ),
        click.option(
            "--facility",
            "facilities",
            multiple=True,
            metavar="TEXT",
            help="Only facilities or units whose name contains TEXT (repeatable).",
        ),
        click.option(
            "--before",
            default=None,
            metavar="DATE",
            help="Latest acceptable date: +30d, YYYY-MM-DD.",
        ),
        click.option(
            "--within-target",
            is_flag=True,
            help="Only slots inside the waiting target of the prescription's priority class.",
        ),
        click.option(
            "--kind",
            type=click.Choice(["visit", "instrumental"]),
            default=None,
            help="Kind of service, needed for --within-target when the class differs (class D).",
        ),
    ]
    for option in reversed(options):
        fn = option(fn)
    return fn


def build_filter(
    app: AppContext,
    provinces: tuple[str, ...],
    municipalities: tuple[str, ...],
    facilities: tuple[str, ...],
    before: str | None,
    within_target: bool,
    kind: str | None,
) -> SlotFilter:
    chosen = validation.provinces(provinces)
    if not chosen and not municipalities:
        chosen = validation.provinces(app.config.provinces)
    return SlotFilter(
        provinces=tuple(chosen),
        municipalities=tuple(validation.free_text(m, what="municipality") for m in municipalities),
        facilities=tuple(validation.free_text(f, what="facility") for f in facilities),
        before=validation.parse_date(before, app.today()) if before else None,
        within_target=within_target,
        kind=kind,
    )


def describe_filter(slot_filter: SlotFilter) -> dict[str, Any]:
    return {
        "provinces": list(slot_filter.provinces),
        "municipalities": list(slot_filter.municipalities),
        "facilities": list(slot_filter.facilities),
        "before": slot_filter.before.isoformat() if slot_filter.before else None,
        "withinTarget": slot_filter.within_target,
    }
