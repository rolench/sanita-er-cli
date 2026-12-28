"""Commands that change something. Each one prepares a plan; only ``confirm`` sends it."""

from __future__ import annotations

from typing import Any

import click

from sanita_er_cli import config as cfg
from sanita_er_cli import cup, people, validation
from sanita_er_cli.commands._common import authority_option, pass_app, profile_option
from sanita_er_cli.commands.bookings import (
    bookings_group,
    find_booking,
    saved_slot,
    waitlists_group,
)
from sanita_er_cli.commands.documents import details, origin_option
from sanita_er_cli.commands.documents import group as documents_group
from sanita_er_cli.context import AppContext
from sanita_er_cli.errors import PolicyError, ValidationError
from sanita_er_cli.people import Person


def how_to_enable(app: AppContext) -> str:
    return (
        "The person can allow it with `enabled = true` under `[changes]` in "
        f"{cfg.config_path(app.env)}, or do it on the website."
    )


def propose(
    app: AppContext, operation: str, person: Person, summary: dict[str, Any], **request: Any
) -> None:
    """Save the plan and show it. Nothing has been sent to the service."""
    shown = {**summary, "for": person.name if not person.is_self else "self"}
    plan = app.plans.create(operation, person.fiscal_code, shown, app.now().timestamp(), **request)
    following = f"Nothing was changed. To carry it out: sanita-er confirm {plan.code}"
    if not app.config.changes_enabled:
        following = f"Nothing was changed. Sending changes is off. {how_to_enable(app)}"
    app.printer.item(
        {
            "plan": shown,
            "sent": False,
            "confirmationCode": plan.code,
            "expiresInSeconds": int(plan.expires - app.now().timestamp()),
            "changesEnabled": app.config.changes_enabled,
            "next": following,
        }
    )


def contacts(
    app: AppContext, person: Person, phone: str | None, email: str | None
) -> tuple[str, str]:
    """The contacts for the appointment: the given ones, or those of the person's own profile."""
    raw: dict[str, Any] = {}
    if not phone or not email:
        raw = app.fse.call("profile.show", person=person.fiscal_code).get("assistito") or {}
    phone, email = phone or raw.get("cellulare"), email or raw.get("email")
    if not phone or not email:
        raise ValidationError(
            "The profile has no phone number or e-mail", hint="Give --phone and --email."
        )
    return validation.phone(phone), validation.email(email)


def contact_options(fn: Any) -> Any:
    fn = click.option("--email", default=None, help="Default: the one in the profile.")(fn)
    return click.option("--phone", default=None, help="Default: the one in the profile.")(fn)


@click.command("book")
@click.argument("nre")
@click.option("--slot", required=True, metavar="CODE", help="`slotCode` from `appointments`.")
@contact_options
@profile_option
@pass_app
def book(
    app: AppContext,
    nre: str,
    slot: str,
    phone: str | None,
    email: str | None,
    as_profile: str | None,
) -> None:
    """Prepare a booking and show exactly what would be booked. Sends nothing."""
    code = validation.nre(nre)
    person = people.resolve(app.fse, as_profile)
    chosen = saved_slot(app, person, code, slot)
    raw, kind = cup.find_prescription(app.fse, person, code)
    phone, email = contacts(app, person, phone, email)
    body = cup.booking_body(raw, kind, chosen, phone, email, app.now())
    propose(
        app,
        "cup.book",
        person,
        {
            "action": "book an appointment",
            "prescription": cup.prescription_view(raw, kind, full=False),
            "appointment": cup.slot_view(chosen, app.today()),
            "contacts": {"phone": phone, "email": email},
        },
        body=body,
    )


@bookings_group.command("cancel")
@click.argument("code")
@authority_option("all")
@click.option("--email", default=None, help="Default: the one in the profile.")
@profile_option
@pass_app
def cancel(
    app: AppContext,
    code: str,
    authorities: tuple[str, ...],
    email: str | None,
    as_profile: str | None,
) -> None:
    """Prepare the cancellation of an appointment. Sends nothing."""
    person = people.resolve(app.fse, as_profile)
    raw = find_booking(app, person, code, authorities, None)
    view = cup.booking_view(raw)
    if not view["cancellable"]:
        raise PolicyError(
            "The health authority does not allow cancelling this appointment online",
            hint="Use the phone channels: `sanita-er info channels`.",
            reason="notCancellable",
        )
    _phone, email = contacts(app, person, "000000", email)
    authority = str(((raw.get("disponibilita") or {}).get("azienda") or {}).get("codiceAzienda"))
    propose(
        app,
        "cup.cancel",
        person,
        {"action": "CANCEL this appointment", "appointment": view},
        path={"id": validation.identifier(cup.booking_id(raw), what="booking id")},
        params={"codiceAzienda": authority, "tipoPrenotazione": raw.get("tipoPrenotazione")},
        headers={"X-User-Email": email},
    )


@waitlists_group.command("join")
@click.argument("nre")
@authority_option(None)
@contact_options
@profile_option
@pass_app
def waitlist_join(
    app: AppContext,
    nre: str,
    authorities: tuple[str, ...],
    phone: str | None,
    email: str | None,
    as_profile: str | None,
) -> None:
    """Prepare the request to join the waiting list of ONE authority. Sends nothing."""
    codes = cup.authority_codes(authorities)
    if len(codes) != 1:
        raise ValidationError("Give exactly one --authority")
    code = validation.nre(nre)
    person = people.resolve(app.fse, as_profile)
    raw, kind = cup.find_prescription(app.fse, person, code)
    phone, email = contacts(app, person, phone, email)
    propose(
        app,
        "cup.waitlist_join",
        person,
        {
            "action": "join a waiting list",
            "authority": cup.AUTHORITIES[codes[0]],
            "prescription": cup.prescription_view(raw, kind, full=False),
            "contacts": {"phone": phone, "email": email},
        },
        body=cup.waitlist_body(raw, codes[0], phone, email),
    )


@waitlists_group.command("leave")
@click.argument("code")
@authority_option(None)
@click.option("--email", default=None, help="Default: the one in the profile.")
@profile_option
@pass_app
def waitlist_leave(
    app: AppContext,
    code: str,
    authorities: tuple[str, ...],
    email: str | None,
    as_profile: str | None,
) -> None:
    """Prepare leaving a waiting list, by the CODE shown by `waitlists list`. Sends nothing."""
    codes = cup.authority_codes(authorities)
    if len(codes) != 1:
        raise ValidationError("Give exactly one --authority")
    person = people.resolve(app.fse, as_profile)
    data = app.fse.call(
        "cup.waitlists", person=person.fiscal_code, params={"codiceAzienda": codes[0]}
    )
    if code not in {str(p.get("codicePrelista")) for p in data.get("listaPreliste") or []}:
        raise ValidationError(f"No waiting list entry {code!r} for {person.label}")
    _phone, email = contacts(app, person, "000000", email)
    propose(
        app,
        "cup.waitlist_leave",
        person,
        {"action": "LEAVE this waiting list", "code": code, "authority": cup.AUTHORITIES[codes[0]]},
        path={"id": validation.identifier(code, what="waiting list code")},
        params={"codiceAzienda": codes[0]},
        headers={"X-User-Email": email},
    )


@documents_group.command("request-export")
@click.option("--from", "since", required=True, metavar="DATE")
@click.option("--to", "until", default="today", show_default=True, metavar="DATE")
@profile_option
@pass_app
def request_export(app: AppContext, since: str, until: str, as_profile: str | None) -> None:
    """Prepare the request of a bulk archive of the documents of a period. Sends nothing."""
    start = validation.parse_date(since, app.today()).isoformat()
    end = validation.parse_date(until, app.today()).isoformat()
    if start > end:
        raise ValidationError("--from is after --to")
    person = people.resolve(app.fse, as_profile)
    propose(
        app,
        "documents.request_export",
        person,
        {"action": "request a bulk archive", "from": start, "to": end},
        body={
            "codiceFiscale": person.fiscal_code,
            "startFilterDate": f"{start}T00:00:00",
            "endFilterDate": f"{end}T23:59:59",
        },
    )


@documents_group.command("mark")
@click.argument("document")
@click.option("--favourite/--no-favourite", default=None)
@click.option("--archived/--no-archived", default=None, help="Archived ones leave the main list.")
@origin_option
@profile_option
@pass_app
def mark(
    app: AppContext,
    document: str,
    favourite: bool | None,
    archived: bool | None,
    origin: str,
    as_profile: str | None,
) -> None:
    """Prepare marking a document as favourite or archived. Sends nothing."""
    if favourite is None and archived is None:
        raise ValidationError("Give --favourite/--no-favourite or --archived/--no-archived")
    person = people.resolve(app.fse, as_profile)
    raw = details(app, person, document, origin)
    body = {
        "codiceFiscale": person.fiscal_code,
        "id": raw.get("id"),
        "origine": raw.get("origine"),
        "archiviato": raw.get("archiviato") if archived is None else archived,
        "preferito": raw.get("preferito") if favourite is None else favourite,
        # Sent back unchanged: this command never touches who can see the document.
        "codiceVisibilita": (raw.get("visibilita") or {}).get("codice"),
    }
    propose(
        app,
        "documents.attributes",
        person,
        {
            "action": "mark a document",
            "document": raw.get("id"),
            "favourite": body["preferito"],
            "archived": body["archiviato"],
        },
        body=body,
    )


@documents_group.command("note")
@click.argument("document")
@click.argument("text")
@origin_option
@profile_option
@pass_app
def note(app: AppContext, document: str, text: str, origin: str, as_profile: str | None) -> None:
    """Prepare writing the personal note of a document (it replaces the current one)."""
    if len(text) > 1000:
        raise ValidationError("The note is longer than 1000 characters")
    person = people.resolve(app.fse, as_profile)
    raw = details(app, person, document, origin)
    propose(
        app,
        "documents.note",
        person,
        {
            "action": "write a note",
            "document": raw.get("id"),
            "currentNote": raw.get("note"),
            "newNote": text,
        },
        path={"id": str(raw.get("id"))},
        body={"codiceFiscale": person.fiscal_code, "origine": raw.get("origine"), "note": text},
    )


@click.command("confirm")
@click.argument("code")
@pass_app
def confirm(app: AppContext, code: str) -> None:
    """Carry out a plan prepared in the last ten minutes. THIS CHANGES REAL DATA.

    An assistant must run this only after showing the plan to the person and getting an explicit
    yes to that very plan. The code works once; the request is never repeated.

    Off by default: it needs `enabled = true` under `[changes]` in the configuration file.
    """
    if not app.config.changes_enabled:
        raise PolicyError(
            "Sending changes is off (experimental, never tried on the real services)",
            hint=how_to_enable(app),
            reason="changesDisabled",
        )
    plan = app.plans.take(code, app.now().timestamp())
    person = people.resolve(app.fse, plan.person)  # the delegation may have ended meanwhile
    data = app.fse.call(
        plan.operation,
        person=person.fiscal_code,
        path=plan.path,
        params=plan.params or None,
        body=plan.body,
        headers=plan.headers,
        confirmed=True,
    )
    result: dict[str, Any] = {"done": True, "plan": plan.summary, "actingAs": person.label}
    made = data.get("prenotazione")
    if isinstance(made, dict):
        made = [made]
    if made:
        result["bookingCodes"] = [
            m.get("codicePrenotazioneAziendale") or m.get("codicePrenotazione") for m in made
        ]
    app.printer.item(result)


COMMANDS = [book, confirm]
