"""Profile, delegations, access log and payments of the FSE."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from sanita_er_cli import people, validation
from sanita_er_cli.commands._common import limit_option, pass_app, profile_option
from sanita_er_cli.commands.documents import out_option, store
from sanita_er_cli.context import AppContext
from sanita_er_cli.errors import ValidationError
from sanita_er_cli.output import col

CONSENTS = {
    "alimentazione": "feeding",
    "consultazione": "consultation",
    "consegnaFse": "onlineDelivery",
    "recuperoStorico": "history",
}


def _name(raw: dict[str, Any]) -> str:
    return f"{raw.get('nome') or ''} {raw.get('cognome') or ''}".strip()


@click.group("profile")
def profile_group() -> None:
    """Personal data, family doctor and consents."""


@profile_group.command("show")
@click.option("--full", is_flag=True, help="Also show fiscal code, contacts and addresses.")
@profile_option
@pass_app
def profile_show(app: AppContext, full: bool, as_profile: str | None) -> None:
    """The profile, with the family doctor and the state of each consent."""
    person = people.resolve(app.fse, as_profile)
    raw = app.fse.call("profile.show", person=person.fiscal_code).get("assistito") or {}
    result: dict[str, Any] = {
        "name": _name(raw),
        "authority": (raw.get("auslAssistenza") or {}).get("descrizione"),
        "doctors": [
            {
                "name": _name(doctor),
                "type": (doctor.get("tipoMedico") or {}).get("descrizione"),
                "since": doctor.get("dataDal"),
                "surgeries": [
                    {
                        key: value
                        for key, value in {
                            "address": s.get("indirizzo"),
                            "phone": s.get("telefono"),
                            "monday": s.get("lunedi"),
                            "tuesday": s.get("martedi"),
                            "wednesday": s.get("mercoledi"),
                            "thursday": s.get("giovedi"),
                            "friday": s.get("venerdi"),
                            "saturday": s.get("sabato"),
                        }.items()
                        if value
                    }
                    for s in doctor.get("ambulatori") or []
                ],
            }
            for doctor in raw.get("medici") or []
        ],
        "consents": {
            name: bool(raw[key].get("consenso")) for key, name in CONSENTS.items() if raw.get(key)
        },
    }
    if full:
        result.update(
            {
                "fiscalCode": raw.get("codiceFiscale"),
                "bornOn": raw.get("dataNascita"),
                "email": raw.get("email"),
                "phone": raw.get("cellulare"),
                "residence": raw.get("residenza"),
                "domicile": raw.get("domicilio"),
            }
        )
    app.printer.item({**result, "actingAs": person.label})


@click.group("delegations")
def delegations_group() -> None:
    """People who delegated you: their NAME is what `--as` expects."""


@delegations_group.command("list")
@click.option("--full", is_flag=True, help="Also show the fiscal codes.")
@pass_app
def delegations_list(app: AppContext, full: bool) -> None:
    """The people you can act for right now (active delegations only)."""
    found = people.delegators(app.fse)
    app.printer.items(
        [people.view(p, full=full) for p in found],
        [col("name", "name"), col("access", "access")],
        kind="delegations",
        extra={"count": len(found), "source": "fse"},
    )


@click.group("activity")
def activity_group() -> None:
    """The access log of the FSE: who looked at what."""


@activity_group.command("list")
@click.option("--from", "since", default="-30d", show_default=True, metavar="DATE")
@click.option("--to", "until", default="today", show_default=True, metavar="DATE")
@limit_option(30)
@profile_option
@pass_app
def activity_list(
    app: AppContext, since: str, until: str, limit: int, as_profile: str | None
) -> None:
    """Accesses and operations. What this CLI does appears here too."""
    person = people.resolve(app.fse, as_profile)
    data = app.fse.call(
        "activity.list",
        person=person.fiscal_code,
        params={
            "from": 1,
            "to": limit,
            "codTipiNotifiche": "",
            # A date without the time makes the service answer 500.
            "dal": f"{validation.parse_date(since, app.today()).isoformat()}T00:00:00",
            "al": f"{validation.parse_date(until, app.today()).isoformat()}T23:59:59",
        },
    )
    rows = [
        {"date": r.get("data"), "type": r.get("tipo"), "action": r.get("azione")}
        for r in data.get("results") or []
    ]
    total = int(data.get("totalCount") or len(rows))
    app.printer.items(
        rows,
        [col("date", "date"), col("type", "type", 30), col("action", "action", 80)],
        kind="activity",
        extra={"total": total, "actingAs": person.label},
        more=total > len(rows),
    )


@click.group("notifications")
def notifications_group() -> None:
    """Which e-mails the FSE sends you."""


@notifications_group.command("settings")
@profile_option
@pass_app
def notifications_settings(app: AppContext, as_profile: str | None) -> None:
    """The notification types and whether each channel is on. Change them on the website."""
    person = people.resolve(app.fse, as_profile)
    data = app.fse.call("notifications.settings", person=person.fiscal_code)
    rows = [
        {
            "type": (r.get("tipoNotifica") or {}).get("descrizione"),
            "channels": [c.get("tipo") for c in r.get("canali") or [] if c.get("selezionato")],
        }
        for r in data.get("results") or []
    ]
    app.printer.items(
        rows,
        [col("type", "type", 70), col("channels", "channels")],
        kind="notifications",
        extra={"actingAs": person.label},
    )


def _payments(app: AppContext, person: people.Person, last: int) -> tuple[list[Any], int]:
    data = app.fse.call("payments.list", person=person.fiscal_code, params={"from": 1, "to": last})
    rows = list(data.get("results") or [])
    return rows, int(data.get("totalCount") or len(rows))


@click.group("payments")
def payments_group() -> None:
    """Payments made through the regional system, and their receipts."""


@payments_group.command("list")
@limit_option(20)
@profile_option
@pass_app
def payments_list(app: AppContext, limit: int, as_profile: str | None) -> None:
    """Payments, newest first. Amounts are in euros."""
    person = people.resolve(app.fse, as_profile)
    raw, total = _payments(app, person, limit)
    rows = [
        {
            "code": p.get("codicePagamento"),
            "date": str(p.get("dataTransazione") or "")[:10],
            "amount": f"{int(p.get('importoTotale') or 0) / 100:.2f}",
            "method": p.get("metodoPagamento"),
        }
        for p in raw
    ]
    app.printer.items(
        rows,
        [
            col("code", "code"),
            col("date", "date"),
            col("amount", "amount"),
            col("method", "method"),
        ],
        kind="payments",
        extra={"total": total, "actingAs": person.label},
        more=total > len(rows),
    )


@payments_group.command("receipt")
@click.argument("code")
@out_option
@profile_option
@pass_app
def payments_receipt(app: AppContext, code: str, out: Path, as_profile: str | None) -> None:
    """Download the receipt of a payment, by the CODE shown by `payments list`."""
    person = people.resolve(app.fse, as_profile)
    raw, _total = _payments(app, person, 500)
    payment = next((p for p in raw if str(p.get("codicePagamento")) == code), None)
    if payment is None:
        raise ValidationError(f"No payment {code!r}", hint="See `sanita-er payments list`.")
    file = app.fse.download(
        "payments.receipt",
        body={
            "pagamento": payment,
            "sessionId": "VOID",
            "ipAddress": "VOID",
            "codiceFiscale": person.fiscal_code,
        },
    )
    path = store(out, file.filename or f"ricevuta-{code}.pdf", file.content)
    app.printer.item(
        {"file": str(path.resolve()), "bytes": len(file.content), "actingAs": person.label}
    )


COMMANDS = [
    profile_group,
    delegations_group,
    activity_group,
    notifications_group,
    payments_group,
]
