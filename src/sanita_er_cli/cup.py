"""Bookings through the FSE: prescriptions, slots in any authority, and the bodies of the requests.

The request bodies reproduce the ones of the web app. Reading them is safe; the ones that change
something are only sent by ``sanita-er confirm``.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sanita_er_cli.errors import UpstreamError, ValidationError
from sanita_er_cli.fse import Fse
from sanita_er_cli.people import Person
from sanita_er_cli.validation import normalize

# The page of the FSE with "Nuova prenotazione SSN": no slot has an address of its own.
BOOKING_URL = "https://www.fascicolo-sanitario.it/fse20/it/private/services"

AUTHORITIES = {
    "080101": "AUSL DI PIACENZA",
    "080102": "AUSL DI PARMA",
    "080103": "AUSL DI REGGIO EMILIA",
    "080104": "AUSL DI MODENA",
    "080105": "AUSL DI BOLOGNA",
    "080106": "AUSL DI IMOLA",
    "080109": "AUSL DI FERRARA",
    "080114": "AUSL DELLA ROMAGNA",
}
REGIME_SSN = "01"
REGIME_PRIVATE = "02"
REGIME_PUBLIC_HEALTH = "03"
SPECIALIST = "SPECIALISTICA"
LABORATORY = "LABORATORIO"
BOOKING_KIND = {SPECIALIST: "ONLINES", LABORATORY: "ONLINEL"}
KIND_OTHER = "ALTRO"
_SYNTHETIC = "syn-"

_PATIENT_KEYS = (
    "nome",
    "cognome",
    "codiceFiscale",
    "sesso",
    "auslAssistenza",
    "auslResidenza",
    "indirizzoResidenza",
    "capResidenza",
    "comuneResidenza",
    "codiceIstatComuneResidenza",
    "provinciaResidenza",
    "indirizzoDomicilio",
    "capDomicilio",
    "comuneDomicilio",
    "codiceIstatComuneDomicilio",
    "provinciaDomicilio",
    "dataNascita",
    "comuneNascita",
    "codiceIstatComuneNascita",
    "codiceCittadinanza",
)
_PRESCRIPTION_KEYS = (
    "codiceSoleRicetta",
    "dataRicetta",
    "descrizioneQuesitoDiagnostico",
    "posizioneTicket",
    "tipoModulisticaPrescrittiva",
    "regimeErogazione",
    "gradoUrgenza",
    "descrizioneGradoUrgenza",
    "statoRicetta",
    "ricettaRossa",
    "ricetta",
    "codiceRicetta",
    "impegnativaDema",
    "medicoPrescrittore",
)
_OPTIONAL_KEYS = ("codiceAutenticazione", "codiceEsenzione", "descrizioneEsenzione")


def authority_codes(values: tuple[str, ...]) -> list[str]:
    """Codes for ``bologna``, ``080105`` or ``all``, in the order given, without repetitions."""
    codes: list[str] = []
    for value in values:
        wanted = normalize(value)
        if wanted in {"all", "tutte"}:
            found = list(AUTHORITIES)
        elif value in AUTHORITIES:
            found = [value]
        else:
            words = set(wanted.split())
            found = [
                code
                for code, name in AUTHORITIES.items()
                if words and words <= set(normalize(name).split())
            ]
            if len(found) != 1:
                raise ValidationError(
                    f"Unknown health authority {value!r}",
                    hint="Use all, or one of: "
                    + ", ".join(n.split()[-1].capitalize() for n in AUTHORITIES.values())
                    + ".",
                )
        codes.extend(c for c in found if c not in codes)
    return codes


# ---------------------------------------------------------------------- prescriptions


def prescriptions(fse: Fse, person: Person, kind: str) -> list[dict[str, Any]]:
    data = fse.call(
        "cup.prescriptions", person=person.fiscal_code, params={"tipoMacroBranca": kind}
    )
    return [e["datiAmministrativi"] for e in data.get("listaImpegnative") or []]


def prescription_code(raw: dict[str, Any]) -> str:
    return str(raw.get("numeroRicetta") or raw.get("codiceSoleRicetta") or "")


def find_prescription(fse: Fse, person: Person, nre: str) -> tuple[dict[str, Any], str]:
    """The prescription ``nre`` of ``person`` and its kind (specialist or laboratory)."""
    for kind in (SPECIALIST, LABORATORY):
        for raw in prescriptions(fse, person, kind):
            if nre in {raw.get("numeroRicetta"), raw.get("codiceSoleRicetta")}:
                owner = str((raw.get("datiAnagraficiAssistitoRicetta") or {}).get("codiceFiscale"))
                if owner.upper() != person.fiscal_code:
                    raise UpstreamError(
                        "The prescription belongs to someone else", service="fse", reason="mismatch"
                    )
                return raw, kind
    raise ValidationError(
        f"No bookable prescription {nre} for {person.label}",
        hint="See `sanita-er prescriptions list` (add --as NAME for someone you act for).",
        reason="unknownPrescription",
    )


def prescription_view(raw: dict[str, Any], kind: str, *, full: bool) -> dict[str, Any]:
    result: dict[str, Any] = {
        "nre": prescription_code(raw),
        "issuedOn": raw.get("dataRicetta"),
        "priority": raw.get("descrizioneGradoUrgenza"),
        "services": [p.get("descrizione") for p in raw.get("listaPrestazioni") or []],
        "kind": "laboratory" if kind == LABORATORY else "specialist",
    }
    if full:
        doctor = raw.get("medicoPrescrittore") or {}
        result["doctor"] = f"{doctor.get('nome', '')} {doctor.get('cognome', '')}".strip()
        result["diagnosticQuestion"] = raw.get("descrizioneQuesitoDiagnostico")
        result["exemption"] = raw.get("codiceEsenzione")
    return result


# ---------------------------------------------------------------------- request bodies


def _patient(raw: dict[str, Any]) -> dict[str, Any]:
    source = raw.get("datiAnagraficiAssistitoRicetta") or {}
    return {key: source.get(key) or "" for key in _PATIENT_KEYS}


def _sex(value: str | None) -> str:
    return "female" if (value or "").strip().upper() in {"F", "FEMALE", "FEMMINA"} else "male"


def administrative_row(raw: dict[str, Any]) -> dict[str, Any]:
    number = str(raw.get("numeroRicetta") or "")
    row: dict[str, Any] = {
        "tipoImpegnativa": "DEMA" if raw.get("impegnativaDema") else "SOLE",
        "numeroRicetta": number,
        **{key: raw.get(key) for key in _PRESCRIPTION_KEYS if key in raw},
        "listaPrestazioni": [
            {
                "codice": service.get("codice"),
                "descrizione": service.get("descrizione"),
                "codiceSecondario": service.get("codiceSecondario") or "",
                "descrizioneSecondaria": "",
                "progressivo": str(service.get("progressivo") or index),
                "numeroRicetta": number,
                "codiceSOLERicetta": raw.get("codiceSoleRicetta"),
                "codiceSOLEPacchetto": "",
            }
            for index, service in enumerate(raw.get("listaPrestazioni") or [], start=1)
        ],
        "datiAnagraficiAssistitoRicetta": _patient(raw),
    }
    row.update({key: raw[key] for key in _OPTIONAL_KEYS if raw.get(key)})
    return row


def first_slots_body(raw: dict[str, Any], authority: str) -> dict[str, Any]:
    """A search that is not the beginning of a booking (both flags are false)."""
    patient = _patient(raw)
    return {
        "codiceFiscaleAssistito": patient["codiceFiscale"],
        "dataNascitaAssistito": patient["dataNascita"],
        "sessoAssistito": _sex(patient["sesso"]),
        "auslAssistenzaAssistito": patient["auslAssistenza"] or patient["auslResidenza"],
        "codiceIstatComuneResidenzaAssistito": patient["codiceIstatComuneResidenza"],
        "codiceAzienda": authority,
        "listaDatiAmministrativi": [administrative_row(raw)],
        "listaStrutture": [],
        "prenotazione": False,
        "cambioAppuntamento": False,
    }


def slots_body(raw: dict[str, Any], kind: str, authority: str, since: date) -> dict[str, Any]:
    return {
        "codiceAzienda": authority,
        "dataDa": since.isoformat(),
        "tipoPrenotazione": BOOKING_KIND[kind],
        "datiAnagraficiAssistito": _patient(raw),
        "listaDatiAmministrativi": [administrative_row(raw)],
    }


def booking_body(
    raw: dict[str, Any], kind: str, slot: dict[str, Any], phone: str, email: str, now: datetime
) -> dict[str, Any]:
    code = str(slot.get("codiceDisponibilita") or "")
    if not code or code.startswith(_SYNTHETIC):
        raise ValidationError("This slot has no code and cannot be booked", reason="notBookable")
    authority = slot.get("azienda") or {}
    unit = slot.get("unitaErogante") or {}
    entry: dict[str, Any] = {
        "listaPrestazioni": [
            {
                "codice": s.get("codice"),
                "descrizione": s.get("descrizione"),
                "codiceSecondario": s.get("codiceSecondario") or "",
                "descrizioneSecondaria": s.get("descrizioneSecondaria") or "",
                "numeroRicetta": s.get("numeroRicetta"),
                "codiceSOLERicetta": s.get("codiceSOLERicetta"),
                "codiceSOLEPacchetto": s.get("codiceSOLEPacchetto"),
                **({"progressivo": str(s["progressivo"])} if s.get("progressivo") else {}),
            }
            for s in slot.get("listaPrestazioni") or []
        ],
        "codiceDisponibilita": code,
        "azienda": {
            "codiceAzienda": authority.get("codiceAzienda"),
            "descrizioneAzienda": authority.get("descrizioneAzienda"),
        },
        "struttura": {"codice": (slot.get("struttura") or {}).get("codice")},
        "unitaErogante": {
            "codice": unit.get("codice") or "",
            "descrizione": unit.get("descrizione") or "",
        },
        "dataDisponibilita": slot.get("dataDisponibilita"),
        "tipoPrenotazione": BOOKING_KIND[kind],
        "bacino": slot.get("bacino") or "B",
    }
    doctor = slot.get("medicoErogante") or {}
    if doctor.get("codiceMedico"):
        surname = doctor.get("cognome") or ""
        entry["medicoErogante"] = {
            "codiceMedico": doctor["codiceMedico"],
            "cognome": surname,
            "nome": "",
            "descrizione": doctor.get("descrizione") or surname,
        }
    return {
        "codiceFiscale": _patient(raw)["codiceFiscale"],
        "listaDisponibilita": [entry],
        "listaDatiAmministrativi": [administrative_row(raw)],
        "datiContatto": {"telefono": phone, "eMail": email},
        "datiPrenotazione": {"dataPrenotazione": now.strftime("%Y-%m-%dT%H:%M")},
        "avvenutaLetturaAvvertenze": "1",
    }


def waitlist_body(raw: dict[str, Any], authority: str, phone: str, email: str) -> dict[str, Any]:
    return {
        "codiceFiscale": _patient(raw)["codiceFiscale"],
        "codiceAzienda": authority,
        "listaDatiAmministrativi": [raw],
        "datiContatto": {"telefono": phone, "eMail": email},
    }


# ---------------------------------------------------------------------- views


def slot_view(raw: dict[str, Any], today: date) -> dict[str, Any]:
    when = str(raw.get("dataDisponibilita") or "")
    day = when[:10]
    result: dict[str, Any] = {
        "date": day or None,
        "facility": (raw.get("struttura") or {}).get("descrizione"),
        "unit": (raw.get("unitaErogante") or {}).get("descrizione"),
        "authority": AUTHORITIES.get(
            str((raw.get("azienda") or {}).get("codiceAzienda")),
            (raw.get("azienda") or {}).get("codiceAzienda"),
        ),
    }
    try:
        result["daysFromToday"] = (date.fromisoformat(day) - today).days
    except ValueError:
        result["daysFromToday"] = None
    if "T" in when:
        result["time"] = when[11:16]
    unit = raw.get("unitaErogante") or {}
    for key, source in (("address", "indirizzo"), ("municipality", "comune")):
        if unit.get(source):
            result[key] = unit[source]
    code = str(raw.get("codiceDisponibilita") or "")
    if code and not code.startswith(_SYNTHETIC):
        result["slotCode"] = code
    if raw.get("avvertenzeAssistito"):
        result["warnings"] = raw["avvertenzeAssistito"]
    if raw.get("importoTotale"):
        result["amount"] = raw["importoTotale"]
    return result


def booking_view(raw: dict[str, Any]) -> dict[str, Any]:
    slot = raw.get("disponibilita") or {}
    unit = slot.get("unitaErogante") or {}
    when = str(slot.get("dataDisponibilita") or "")
    disabled = raw.get("listaFunzionalitaDisabilitate") or []
    return {
        "code": raw.get("codicePrenotazioneAziendale") or raw.get("codicePrenotazione"),
        "date": when[:10] or None,
        "time": when[11:16] or None,
        "services": [s.get("descrizione") for s in slot.get("listaPrestazioni") or []],
        "facility": (slot.get("struttura") or {}).get("descrizione"),
        "unit": unit.get("descrizione"),
        "address": ", ".join(str(unit[k]) for k in ("indirizzo", "comune") if unit.get(k)) or None,
        "authority": (slot.get("azienda") or {}).get("descrizioneAzienda"),
        "status": slot.get("stato"),
        "cancelBy": slot.get("dataMassimoAnnullo"),
        "cancellable": "CN" not in disabled,
        "documents": [
            name
            for name, key in (("reminder", "allegatoA"), ("costs", "allegatoB"))
            if raw.get(key)
        ],
        "paymentUrl": raw.get("allegatoD") if raw.get("importoTotale") else None,
    }


def bookings(
    fse: Fse, person: Person, authorities: list[str], *, since: date | None, private: bool
) -> list[dict[str, Any]]:
    regimes = [REGIME_PRIVATE] if private else [REGIME_SSN, REGIME_PUBLIC_HEALTH]
    found: list[dict[str, Any]] = []
    for authority in authorities:
        params: dict[str, Any] = {"regimiErogazione": regimes, "codiceAzienda": authority}
        if since:
            params["dataDa"] = since.isoformat()
        data = fse.call("cup.bookings", person=person.fiscal_code, params=params)
        found.extend(data.get("listaPrenotazioni") or [])
    return found


def prescription_numbers(raw: dict[str, Any]) -> str:
    """The value of X-Ricetta-Number, which the service requires to hand out a document."""
    rows = [
        *(raw.get("listaDatiAmministrativi") or []),
        *((raw.get("disponibilita") or {}).get("listaPrestazioni") or []),
    ]
    numbers = [str(r.get("numeroRicetta") or "").strip() for r in rows]
    return ",".join(dict.fromkeys(n for n in numbers if n)) or "null"


def booking_id(raw: dict[str, Any]) -> str:
    """The identifier the cancellation needs: it depends on how the appointment was booked."""
    own, company = raw.get("codicePrenotazione"), raw.get("codicePrenotazioneAziendale")
    first, second = (company, own) if raw.get("tipoPrenotazione") == KIND_OTHER else (own, company)
    return str(first or second or "")
