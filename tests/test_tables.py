"""Header-driven extraction used by the list pages."""

from __future__ import annotations

from sanita_er_cli import tables

from .conftest import fixture_text


def test_extract_rows_uses_the_page_headers() -> None:
    rows = tables.extract_rows(fixture_text("bookings.html"))
    assert rows == [
        {
            "dataAppuntamento": "10/12/2026 09:30",
            "struttura": "OSPEDALE DI ESEMPIO",
            "prestazione": "VISITA DI ESEMPIO",
        },
        {
            "dataAppuntamento": "15/12/2026 11:00",
            "struttura": "POLIAMBULATORIO DI ESEMPIO",
            "prestazione": "ECOGRAFIA DI ESEMPIO",
        },
    ]


def test_extract_rows_empty_page() -> None:
    assert tables.extract_rows(fixture_text("bookings_empty.html")) == []


def test_extract_rows_skips_rows_that_do_not_match_the_header() -> None:
    html = "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td></tr><tr><td>1</td><td>2</td></tr></table>"
    assert tables.extract_rows(html) == [{"a": "1", "b": "2"}]


def test_extract_recipes_reads_the_hidden_nre() -> None:
    recipes = tables.extract_recipes(fixture_text("recipes_list.html"))
    assert [(r["index"], r["nre"], r["description"]) for r in recipes] == [
        (0, "080A00000000001", "VISITA DI ESEMPIO"),
        (1, "080A00000000002", "ECOGRAFIA DI ESEMPIO"),
    ]


def test_extract_recipes_marks_an_odd_value_without_inventing_an_nre() -> None:
    html = (
        '<table><tr><td><input type="hidden" name="hid0" value="oops"></td><td>X</td></tr></table>'
    )
    assert tables.extract_recipes(html)[0]["nre"] is None


def test_camel() -> None:
    assert tables.camel("Data appuntamento") == "dataAppuntamento"
    assert tables.camel("Prestazione") == "prestazione"
    assert tables.camel("   ") == ""
