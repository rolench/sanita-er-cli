"""Table layouts: which columns each command shows on a terminal."""

from __future__ import annotations

from sanita_er_cli.output import col

SLOTS = [
    col("date", "date"),
    col("days", "daysFromToday"),
    col("facility", "facility", 34),
    col("municipality", "municipality", 24),
    col("prov", "province"),
    col("unit", "unit", 40),
]
SLOTS_TARGET = [*SLOTS[:2], col("in target", "withinTarget"), *SLOTS[2:]]

DELEGATIONS = [col("index", "index"), col("person", "label", 60)]
RECIPES = [col("#", "index"), col("nre", "nre"), col("description", "description", 70)]
PRIORITIES = [
    col("class", "class"),
    col("name", "name"),
    col("visit days", "maxDaysVisit"),
    col("exam days", "maxDaysInstrumental"),
    col("note", "note", 60),
]
CHANNELS = [col("channel", "name", 40), col("contact", "contact", 34), col("when", "when", 70)]
CHECKS = [col("check", "check"), col("ok", "ok"), col("detail", "detail", 80)]
