"""``sanita-er delegations``: the people the account holder can act for (experimental)."""

from __future__ import annotations

import click

from sanita_er_cli import views
from sanita_er_cli.commands._common import pass_app
from sanita_er_cli.context import AppContext


@click.group("delegations")
def group() -> None:
    """People you hold a delegation for. Experimental: read from the page's user-switch links."""


@group.command("list")
@pass_app
def list_(app: AppContext) -> None:
    """List the delegations: the INDEX is what `--as` expects.

    The list comes from the "switch user" links CUPWeb shows after sign-in. If it is empty,
    open CUPWeb in a browser, find the user-switch control and read the number at the end of its
    `relazioneTutelaIndex=` link.
    """
    with app.session() as cupweb:
        people = cupweb.delegations()
        acting_as = cupweb.profile
    app.printer.items(
        people,
        views.DELEGATIONS,
        kind="delegations",
        extra={"count": len(people), "actingAs": acting_as, "source": "cupweb.it"},
    )


COMMANDS = [group]
