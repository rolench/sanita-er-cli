"""Prescriptions, appointments and waiting lists, read through the FSE."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import click

from sanita_er_cli import config as cfg
from sanita_er_cli import cup, people, validation
from sanita_er_cli.commands._common import (
    authority_option,
    limit_option,
    pass_app,
    profile_option,
)
from sanita_er_cli.commands.documents import out_option, store
from sanita_er_cli.context import AppContext
from sanita_er_cli.errors import UpstreamError, ValidationError
from sanita_er_cli.fse import link_params
from sanita_er_cli.output import col
from sanita_er_cli.people import Person

KINDS = {"specialist": cup.SPECIALIST, "laboratory": cup.LABORATORY}
BOOKING_COLUMNS = [
    col("code", "code"),
    col("date", "date"),
    col("time", "time"),
    col("services", "services", 40),
    col("facility", "facility", 34),
    col("address", "address", 40),
    col("status", "status", 16),
]
ATTACHMENTS = {"reminder": "allegatoA", "costs": "allegatoB", "payment": "allegatoC"}
# How long the slots shown by `appointments` can be used by `book`.
SLOTS_TTL_SECONDS = 600


@click.group("prescriptions")
def prescriptions_group() -> None:
    """Prescriptions (impegnative) that can still be booked."""


@prescriptions_group.command("list")
@click.option("--kind", type=click.Choice(sorted(KINDS)), default=None, help="Default: both.")
@click.option("--full", is_flag=True, help="Also show doctor, exemption and diagnostic question.")
@profile_option
@pass_app
def prescriptions_list(
    app: AppContext, kind: str | None, full: bool, as_profile: str | None
) -> None:
    """The NRE, priority and services of each prescription you can book."""
    person = people.resolve(app.fse, as_profile)
    rows = [
        cup.prescription_view(raw, code, full=full)
        for code in ([KINDS[kind]] if kind else [cup.SPECIALIST, cup.LABORATORY])
        for raw in cup.prescriptions(app.fse, person, code)
    ]
    app.printer.items(
        rows,
        [
            col("nre", "nre"),
            col("issued", "issuedOn"),
            col("priority", "priority", 24),
            col("services", "services", 60),
        ],
        kind="prescriptions",
        extra={"count": len(rows), "actingAs": person.label, "source": "fse"},
    )


@click.group("bookings")
def bookings_group() -> None:
    """Appointments already booked, and the past ones, in every health authority."""


def _show(
    app: AppContext,
    kind: str,
    as_profile: str | None,
    authorities: tuple[str, ...],
    private: bool,
    limit: int,
    since: date | None,
) -> None:
    codes = cup.authority_codes(authorities)
    person = people.resolve(app.fse, as_profile)
    rows = [
        cup.booking_view(raw)
        for raw in cup.bookings(app.fse, person, codes, since=since, private=private)
    ]
    if kind == "history":
        today = app.today().isoformat()
        rows = [r for r in rows if (r["date"] or "") < today]
    rows.sort(key=lambda r: (r["date"] or "", r["time"] or ""), reverse=kind == "history")
    app.printer.items(
        rows[:limit],
        BOOKING_COLUMNS,
        kind=kind,
        extra={
            "count": len(rows),
            "authorities": [cup.AUTHORITIES[c] for c in codes],
            "actingAs": person.label,
            "source": "fse",
        },
        more=len(rows) > limit,
    )


private_option = click.option(
    "--private", is_flag=True, help="Private practice (libera professione) instead of SSN."
)


@bookings_group.command("list")
@authority_option("all")
@private_option
@profile_option
@limit_option(50)
@pass_app
def bookings_list(
    app: AppContext,
    authorities: tuple[str, ...],
    private: bool,
    as_profile: str | None,
    limit: int,
) -> None:
    """Upcoming appointments. By default every authority is asked, one after the other."""
    _show(app, "bookings", as_profile, authorities, private, limit, None)


@bookings_group.command("history")
@click.option("--from", "since", default="-365d", show_default=True, metavar="DATE")
@authority_option("all")
@private_option
@profile_option
@limit_option(50)
@pass_app
def bookings_history(
    app: AppContext,
    since: str,
    authorities: tuple[str, ...],
    private: bool,
    as_profile: str | None,
    limit: int,
) -> None:
    """Past appointments since a date, newest first."""
    start = validation.parse_date(since, app.today())
    _show(app, "history", as_profile, authorities, private, limit, start)


def find_booking(
    app: AppContext, person: Person, code: str, authorities: tuple[str, ...], since: date | None
) -> dict[str, Any]:
    for authority in cup.authority_codes(authorities):
        for raw in cup.bookings(app.fse, person, [authority], since=since, private=False):
            if code in {raw.get("codicePrenotazioneAziendale"), raw.get("codicePrenotazione")}:
                return raw
    raise ValidationError(
        f"No appointment {code!r} for {person.label}",
        hint="See `sanita-er bookings list`; for past ones give --from DATE.",
        reason="unknownBooking",
    )


@bookings_group.command("document")
@click.argument("code")
@click.option(
    "--type",
    "kind",
    type=click.Choice(sorted(ATTACHMENTS)),
    default="reminder",
    show_default=True,
    help="reminder: the appointment sheet with the preparation notes.",
)
@click.option("--from", "since", default=None, metavar="DATE", help="Needed for past ones.")
@authority_option("all")
@out_option
@profile_option
@pass_app
def bookings_document(
    app: AppContext,
    code: str,
    kind: str,
    since: str | None,
    authorities: tuple[str, ...],
    out: Path,
    as_profile: str | None,
) -> None:
    """Download the sheet of an appointment, by the CODE shown by `bookings list`."""
    start = validation.parse_date(since, app.today()) if since else None
    person = people.resolve(app.fse, as_profile)
    raw = find_booking(app, person, code, authorities, start)
    path, params = link_params(str(raw.get(ATTACHMENTS[kind]) or ""))
    parts = path.strip("/").split("/")
    if len(parts) != 5 or parts[2] != "prenotazioni" or parts[4] != "documento":
        raise UpstreamError(f"This appointment has no {kind} document", service="fse")
    file = app.fse.download(
        "cup.booking_document",
        person=person.fiscal_code,
        path={"id": parts[3]},
        params=params,
        headers={"X-Ricetta-Number": cup.prescription_numbers(raw)},
    )
    saved = store(out, file.filename or f"prenotazione-{code}-{kind}.pdf", file.content)
    app.printer.item(
        {"file": str(saved.resolve()), "bytes": len(file.content), "actingAs": person.label}
    )


@click.group("waitlists")
def waitlists_group() -> None:
    """Official waiting lists (preliste): where offered, the alternative to polling."""


@waitlists_group.command("list")
@authority_option("all")
@profile_option
@pass_app
def waitlists_list(app: AppContext, authorities: tuple[str, ...], as_profile: str | None) -> None:
    """The waiting lists you are on."""
    codes = cup.authority_codes(authorities)
    person = people.resolve(app.fse, as_profile)
    rows: list[dict[str, Any]] = []
    for code in codes:
        data = app.fse.call(
            "cup.waitlists", person=person.fiscal_code, params={"codiceAzienda": code}
        )
        rows.extend(
            {
                "code": raw.get("codicePrelista"),
                "authority": cup.AUTHORITIES[code],
                "authorityCode": code,
                "status": raw.get("stato"),
                "services": [
                    s.get("descrizione")
                    for row in raw.get("listaDatiAmministrativi") or []
                    for s in row.get("listaPrestazioni") or []
                ],
            }
            for raw in data.get("listaPreliste") or []
        )
    app.printer.items(
        rows,
        [col("code", "code"), col("authority", "authority"), col("services", "services", 60)],
        kind="waitlists",
        extra={"count": len(rows), "actingAs": person.label, "source": "fse"},
    )


# ---------------------------------------------------------------------- bookable appointments


def _slots_file(app: AppContext) -> Path:
    return cfg.state_dir(app.env) / "appointments.json"


def saved_slot(app: AppContext, person: Person, nre: str, code: str) -> dict[str, Any]:
    """A slot shown by the last `appointments`: `book` never works on anything else."""
    try:
        saved = json.loads(_slots_file(app).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    fresh = app.now().timestamp() - float(saved.get("at") or 0) <= SLOTS_TTL_SECONDS
    if fresh and saved.get("person") == person.fiscal_code and saved.get("nre") == nre:
        for slot in saved.get("slots") or []:
            if slot.get("codiceDisponibilita") == code:
                return dict(slot)
    raise ValidationError(
        "This slot is not among the ones just shown for this prescription and person",
        hint="Run `sanita-er appointments NRE --authority NAME` again: slots expire in minutes.",
        reason="unknownSlot",
    )


@click.command("appointments")
@click.argument("nre")
@authority_option(None)
@click.option("--from", "since", default="today", show_default=True, metavar="DATE")
@profile_option
@limit_option(30)
@pass_app
def appointments(
    app: AppContext,
    nre: str,
    authorities: tuple[str, ...],
    since: str,
    as_profile: str | None,
    limit: int,
) -> None:
    """Bookable appointments (day and time) in ONE authority, with the code `book` needs.

    This is the search the website runs when a booking starts, so use it when you mean to book: to
    compare facilities use `slots`. It books nothing. Not yet exercised on the real service.
    """
    codes = cup.authority_codes(authorities)
    if len(codes) != 1:
        raise ValidationError("Give exactly one --authority")
    start = validation.parse_date(since, app.today())
    code = validation.nre(nre)
    person = people.resolve(app.fse, as_profile)
    raw, kind = cup.find_prescription(app.fse, person, code)
    data = app.fse.call("cup.slots", body=cup.slots_body(raw, kind, codes[0], start))
    found = data.get("disponibilita") or data.get("listaDisponibilita") or []
    cfg.write_private(
        _slots_file(app),
        json.dumps(
            {
                "at": app.now().timestamp(),
                "person": person.fiscal_code,
                "nre": code,
                "slots": found,
            },
            ensure_ascii=False,
        ),
    )
    rows = [cup.slot_view(s, app.today()) for s in found]
    app.printer.items(
        rows[:limit],
        [
            col("date", "date"),
            col("time", "time"),
            col("facility", "facility", 34),
            col("address", "address", 34),
            col("municipality", "municipality", 20),
            col("slot", "slotCode"),
        ],
        kind="appointments",
        extra={
            "count": len(rows),
            "prescription": cup.prescription_view(raw, kind, full=False),
            "actingAs": person.label,
            "source": "fse",
        },
        more=len(rows) > limit,
    )


COMMANDS = [prescriptions_group, bookings_group, waitlists_group, appointments]
