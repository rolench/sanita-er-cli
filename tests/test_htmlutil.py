"""The tolerant HTML tree."""

from __future__ import annotations

from sanita_er_cli import htmlutil


def test_unclosed_cells_and_rows_are_closed_by_the_next_one() -> None:
    root = htmlutil.parse("<table><tr><td>a<td>b<tr><td>c<td>d</table>")
    rows = root.find_all("tr")
    assert [[c.text() for c in r.find_all("td")] for r in rows] == [["a", "b"], ["c", "d"]]


def test_entities_comments_and_scripts() -> None:
    root = htmlutil.parse(
        "<p>Priorit&agrave;&nbsp;1<!-- hidden --><script>var x = '<td>no</td>';</script> ok</p>"
    )
    assert root.text() == "Priorità 1 ok"
    assert root.find_all("td") == []


def test_attributes_classes_and_ancestors() -> None:
    root = htmlutil.parse(
        "<table class='a b'><tr><td title=\"x &amp; y\" id=c1><input name=n value=v></td></tr></table>"
    )
    cell = root.find("td")
    assert cell is not None and cell.get("title") == "x & y"
    table = root.find("table")
    assert table is not None and table.classes == {"a", "b"}
    field = root.find("input")
    assert field is not None and field.ancestor("table") is table and field.ancestor("ul") is None
    assert root.find_all("td", id_="c1") == [cell]
    assert root.find_all("table", class_="b") == [table]


def test_stray_end_tags_and_br() -> None:
    root = htmlutil.parse("</div><p>one<br>two</p></span>")
    assert root.text() == "one two"


def test_visible_text_squashes_whitespace() -> None:
    assert htmlutil.visible_text("<div>\n  a \xa0 b\n</div>") == "a b"
