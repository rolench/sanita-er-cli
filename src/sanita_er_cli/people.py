"""Who the answer is about: the account holder, or someone who delegated them.

The FSE and CUPWeb list the delegations in different orders, so a position in a list must never
identify a person. ``--as`` takes a name or a fiscal code, checked against the *active* delegations.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sanita_er_cli.errors import ValidationError
from sanita_er_cli.fse import Fse
from sanita_er_cli.validation import normalize

SELF_WORDS = {"self", "me"}
ACTIVE = "ATTIVO"


@dataclass(frozen=True)
class Person:
    fiscal_code: str
    name: str
    is_self: bool = False
    access: str | None = None

    @property
    def label(self) -> str:
        return "self" if self.is_self else self.name


def names_match(wanted: str, name: str) -> bool:
    """Every word of ``wanted`` is a word of ``name``: ``rossi`` or ``maria rossi``."""
    words = normalize(wanted).split()
    return bool(words) and set(words) <= set(normalize(name).split())


def same_name(one: str, other: str) -> bool:
    return names_match(one, other) and names_match(other, one)


def pick(wanted: str, names: list[str]) -> int:
    """The position of the only name that matches, or an error that lists the choices."""
    if wanted.strip().isdigit():
        raise ValidationError(
            "--as takes a name, not a number",
            hint="The two services number delegations differently. Use the person's name.",
            reason="personByNumber",
        )
    found = [i for i, name in enumerate(names) if names_match(wanted, name)]
    if len(found) == 1:
        return found[0]
    choices = ", ".join(names) or "nobody"
    problem = "matches more than one person" if found else "has no active delegation"
    raise ValidationError(
        f"{wanted!r} {problem}",
        hint=f"You can act for: {choices}. See `sanita-er delegations list`.",
        reason="unknownPerson",
    )


def delegators(fse: Fse) -> list[Person]:
    """The people the account holder can act for right now.

    In a delegation ``codiceFiscale`` is the delegate, that is the account holder: the person whose
    record it opens is ``richiedente``.
    """
    own = fse.tokens.fiscal_code
    people: dict[str, Person] = {}
    for entry in fse.call("profile.people", person=own).get("deleghe") or []:
        who = entry.get("richiedente") or {}
        code = str(who.get("codiceFiscale") or "").upper()
        if entry.get("stato") != ACTIVE or not code or code == own:
            continue
        name = " ".join(str(who.get(k) or "").strip() for k in ("nome", "cognome")).strip()
        access = (entry.get("profilo") or {}).get("descrizione")
        people[code] = Person(code, name, access=access)
    return list(people.values())


def resolve(fse: Fse, wanted: str | None) -> Person:
    own = fse.tokens.fiscal_code
    if wanted is None or wanted.strip().lower() in SELF_WORDS or wanted.strip().upper() == own:
        return Person(own, "self", is_self=True)
    people = delegators(fse)
    by_code = next((p for p in people if p.fiscal_code == wanted.strip().upper()), None)
    return by_code or people[pick(wanted, [p.name for p in people])]


def view(person: Person, *, full: bool) -> dict[str, Any]:
    result: dict[str, Any] = {"name": person.name, "access": person.access}
    if full:
        result["fiscalCode"] = person.fiscal_code
    return result
