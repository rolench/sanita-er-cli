"""Priority classes and the parsing of CUPWeb's priority label."""

from __future__ import annotations

from sanita_er_cli import knowledge


def test_parse_priority() -> None:
    assert knowledge.parse_priority("1-D (entro 30/60gg)") == {
        "raw": "1-D (entro 30/60gg)",
        "class": "D",
        "days": [30, 60],
    }
    assert knowledge.parse_priority("2-B (entro 10gg)")["days"] == [10]
    assert knowledge.parse_priority("???") == {"raw": "???", "class": None, "days": []}


def test_max_days_depends_on_the_kind_only_when_it_differs() -> None:
    assert knowledge.PRIORITIES["B"].max_days(None) == 10
    assert knowledge.PRIORITIES["P"].max_days("visit") == 120
    d = knowledge.PRIORITIES["D"]
    assert d.max_days(None) is None
    assert d.max_days("visit") == 30
    assert d.max_days("instrumental") == 60
    assert knowledge.PRIORITIES["U"].max_days(None) is None
