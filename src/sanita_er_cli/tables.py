"""Header-driven table extraction for the CUPWeb pages that list rows (bookings, waiting lists).

These pages are read without knowing their exact columns: each data row becomes a dict keyed by the
camelCased header text, so a wording change upstream shows up as different keys instead of
silently dropping data. The prescription list additionally exposes the NRE kept in hidden inputs.
"""

from __future__ import annotations

import re
from typing import Any

from sanita_er_cli import htmlutil, validation

_HID_RE = re.compile(r"^hid(\d+)$")
_NRE_RE = re.compile(r"^[0-9A-Z]{15}$")


def camel(text: str) -> str:
    words = validation.normalize(text).split()
    if not words:
        return ""
    return words[0] + "".join(w.capitalize() for w in words[1:])


def _cells(row: htmlutil.Node) -> list[htmlutil.Node]:
    return [c for c in row.children if isinstance(c, htmlutil.Node) and c.tag in {"td", "th"}]


def extract_rows(html: str) -> list[dict[str, Any]]:
    """Every data row of every table that has a header row, as ``{camelHeader: text}`` dicts."""
    root = htmlutil.parse(html)
    rows: list[dict[str, Any]] = []
    for table in root.find_all("table"):
        headers: list[str] = []
        for tr in table.find_all("tr"):
            cells = _cells(tr)
            if cells and all(c.tag == "th" for c in cells):
                headers = [c.text() for c in cells]
                continue
            data = [c for c in cells if c.tag == "td"]
            if not headers or len(data) != len(headers):
                continue
            record: dict[str, Any] = {}
            for header, cell in zip(headers, data, strict=True):
                key = camel(header) or f"col{len(record)}"
                if cell.text() and key not in record:
                    record[key] = cell.text()
            if record:
                rows.append(record)
    return rows


def extract_recipes(html: str) -> list[dict[str, Any]]:
    """The prescriptions of the first wizard step: NRE (hidden ``hidN`` inputs) and row text."""
    root = htmlutil.parse(html)
    recipes: list[dict[str, Any]] = []
    for node in root.find_all("input"):
        match = _HID_RE.match(node.get("name"))
        if not match:
            continue
        nre = node.get("value").strip().upper()
        row = node.ancestor("tr")
        cells = [c.text() for c in _cells(row) if c.text()] if row is not None else []
        recipes.append(
            {
                "index": int(match.group(1)),
                "nre": nre if _NRE_RE.match(nre) else None,
                "description": next((c for c in cells if c != nre), None),
                "cells": [c for c in cells if c != nre],
            }
        )
    return recipes
