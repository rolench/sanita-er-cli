"""The slot-list parser and the filters, on a synthetic page with CUPWeb's markup."""

from __future__ import annotations

from datetime import date

import pytest

from sanita_er_cli import slots
from sanita_er_cli.errors import ValidationError

from .conftest import fixture_text

TODAY = date(2026, 11, 2)


@pytest.fixture
def page() -> slots.SlotsPage:
    return slots.parse_slots_page(fixture_text("slots_step2.html"))


def test_open_page(page: slots.SlotsPage) -> None:
    assert page.state == slots.STATE_OPEN
    assert page.step == (2, 4)
    assert len(page.slots) == 13
    first = page.slots[0]
    assert first.facility == "POLIAMBULATORIO ALFA"
    assert first.on == date(2026, 11, 5)
    assert (first.municipality, first.province) == ("Reggio Emilia", "RE")
    assert first.services == "all"


def test_recipe_details(page: slots.SlotsPage) -> None:
    recipe = page.recipe
    assert recipe.nre == "080A00000000001"
    assert recipe.issued_on == date(2026, 10, 1)
    assert recipe.company == "AUSL DI MODENA"
    assert recipe.priority == {"raw": "1-D (entro 30/60gg)", "class": "D", "days": [30, 60]}
    assert recipe.services == ["ESAME DI ESEMPIO"]
    assert recipe.doctor == "MEDICO DI ESEMPIO"
    assert recipe.diagnostic_question == "quesito diagnostico di esempio"


def test_address_gives_municipality_and_province(page: slots.SlotsPage) -> None:
    where = {s.facility: (s.municipality, s.province) for s in page.slots}
    assert where["OSPEDALE BETA POLIAMBULATORI"] == ("Modena", "MO")
    assert where["CASA DI CURA GAMMA"] == ("Castelfranco Emilia", "MO")
    # a name that sounds like Modena but whose address is in another province
    assert where["C.C. VILLA MODENESE"][1] == "RE"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("VIA X 1 - MODENA| - MODENA - MO", ("Modena", "MO")),
        (
            "AMB. - VIA ROMA,7 - CASTELFRANCO E. - - CASTELFRANCO EMILIA - MO",
            ("Castelfranco Emilia", "MO"),
        ),
        ("Osp. Iota - Via di Esempio, 9 - CASTELNOVO MONTI - RE", ("Castelnovo Monti", "RE")),
        ("no structure here", (None, None)),
        ("VIA X - REGGIO - Italia", (None, None)),
    ],
)
def test_split_address(title: str, expected: tuple[str | None, str | None]) -> None:
    assert slots.split_address(title) == expected


def test_province_filter_is_exact_not_a_text_search(page: slots.SlotsPage) -> None:
    mo = slots.SlotFilter(provinces=("MO",)).apply(page, TODAY)
    assert [s.facility for s in mo] == [
        "OSPEDALE BETA POLIAMBULATORI",
        "CASA DI CURA GAMMA",
    ]
    assert "C.C. VILLA MODENESE" not in {s.facility for s in mo}


def test_municipality_facility_and_date_filters(page: slots.SlotsPage) -> None:
    by_city = slots.SlotFilter(municipalities=("castelfranco",)).apply(page, TODAY)
    assert [s.municipality for s in by_city] == ["Castelfranco Emilia"]
    by_name = slots.SlotFilter(facilities=("delta",)).apply(page, TODAY)
    assert {s.facility for s in by_name} == {"C.C. DELTA - PARMA"}
    soon = slots.SlotFilter(provinces=("MO", "RE"), before=date(2026, 11, 6)).apply(page, TODAY)
    assert {s.on for s in soon} <= {date(2026, 11, 5), date(2026, 11, 6)}
    both = slots.SlotFilter(provinces=("MO",), municipalities=("reggio",)).apply(page, TODAY)
    assert {s.province for s in both} == {"MO", "RE"}


def test_no_area_filter_keeps_everything(page: slots.SlotsPage) -> None:
    assert len(slots.SlotFilter().apply(page, TODAY)) == 13


def test_within_target_needs_the_kind_for_class_d(page: slots.SlotsPage) -> None:
    with pytest.raises(ValidationError) as err:
        slots.SlotFilter(within_target=True).apply(page, TODAY)
    assert err.value.reason == "ambiguousTarget"
    visit = slots.SlotFilter(within_target=True, kind="visit").apply(page, TODAY)
    assert {s.on for s in visit} == {date(2026, 11, 5), date(2026, 11, 6), date(2026, 11, 11)}
    later = date(2026, 12, 15)  # 30 days end on 14 Jan, 60 days on 13 Feb
    near = slots.SlotFilter(within_target=True, kind="visit").apply(page, later)
    far = slots.SlotFilter(within_target=True, kind="instrumental").apply(page, later)
    assert 0 < len(near) < len(far)


def test_within_target_uses_the_single_number_of_the_label() -> None:
    page = slots.parse_slots_page(fixture_text("slots_step2.html"))
    page.recipe.priority = {"raw": "x", "class": None, "days": [12]}
    matches = slots.SlotFilter(within_target=True).apply(page, TODAY)
    assert all((s.on - TODAY).days <= 12 for s in matches)


def test_slot_to_dict(page: slots.SlotsPage) -> None:
    item = page.slots[1].to_dict(TODAY, 30)
    assert item["date"] == "2026-11-06"
    assert item["daysFromToday"] == 4
    assert item["withinTarget"] is True
    assert "withinTarget" not in page.slots[1].to_dict(TODAY)


def test_closed_page() -> None:
    page = slots.parse_slots_page(fixture_text("slots_closed.html"))
    assert page.state == slots.STATE_CLOSED
    assert page.step == (1, 4)
    assert page.slots == []


def test_unknown_and_empty_pages() -> None:
    assert slots.parse_slots_page(fixture_text("slots_unknown.html")).state == slots.STATE_UNKNOWN
    empty = slots.parse_slots_page("<p>Nessuna disponibilità per le prestazioni richieste</p>")
    assert empty.state == slots.STATE_EMPTY
    table_without_rows = (
        '<table class="tbElenco" summary="Elenco risultati"><tbody></tbody></table>'
    )
    assert slots.parse_slots_page(table_without_rows).state == slots.STATE_EMPTY


def test_a_closed_page_with_an_empty_table_is_closed() -> None:
    page = fixture_text("slots_closed.html").replace(
        "</body>", '<table class="tbElenco" summary="Elenco risultati"></table></body>'
    )
    assert slots.parse_slots_page(page).state == slots.STATE_CLOSED


def test_not_bookable_in_your_own_authority() -> None:
    page = (
        "<body>Passo 2 / 4 <p>Le prestazioni prescritte non sono prenotabili nella tua "
        '"Azienda di assistenza" tramite questo servizio.</p>'
        '<table class="tbElenco" summary="Elenco risultati"></table></body>'
    )
    assert slots.parse_slots_page(page).state == slots.STATE_ELSEWHERE
