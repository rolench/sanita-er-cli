"""``sanita-er recipes``: the prescriptions CUPWeb offers for booking (experimental)."""

from __future__ import annotations

from pathlib import Path

import click

from sanita_er_cli import views
from sanita_er_cli.commands._common import dump_html, pass_app, profile_option, save_html_option
from sanita_er_cli.context import AppContext


@click.group("recipes")
def group() -> None:
    """Prescriptions (impegnative) you can book. Experimental: read from the first wizard step."""


@group.command("list")
@profile_option
@save_html_option
@pass_app
def list_(app: AppContext, as_profile: str | None, save_html: Path | None) -> None:
    """List the NRE and description of each prescription CUPWeb shows for booking."""
    with app.session(as_profile) as cupweb:
        recipes, raw = cupweb.recipes()
        acting_as = cupweb.profile
    dump_html(save_html, raw)
    app.printer.items(
        recipes,
        views.RECIPES,
        kind="recipes",
        extra={"count": len(recipes), "actingAs": acting_as, "source": "cupweb.it"},
    )


COMMANDS = [group]
