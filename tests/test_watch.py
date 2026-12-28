"""The polling engine: stop rules, events, error tolerance. No network, no waiting."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from sanita_er_cli import slots, watch
from sanita_er_cli.errors import (
    LoginRequired,
    NetworkError,
    NoMatch,
    SaniError,
    UpstreamError,
)

from .conftest import Clock, fixture_text

MO = slots.SlotFilter(provinces=("MO",))
INTERVAL = 600


@pytest.fixture
def pages() -> dict[str, slots.SlotsPage]:
    full = slots.parse_slots_page(fixture_text("slots_step2.html"))
    only_rn_far = replace(full, slots=[s for s in full.slots if s.province == "RE"])
    one_rn = replace(full, slots=[s for s in full.slots if s.facility.startswith("OSPEDALE BETA")])
    other_rn = replace(full, slots=[s for s in full.slots if s.facility.startswith("CASA DI CURA")])
    return {
        "closed": slots.parse_slots_page(fixture_text("slots_closed.html")),
        "none": only_rn_far,
        "a": one_rn,
        "b": other_rn,
        "unknown": slots.parse_slots_page(fixture_text("slots_unknown.html")),
    }


class Harness:
    def __init__(self, clock: Clock, script: list[Any], options: watch.WatchOptions) -> None:
        self.events: list[dict[str, Any]] = []
        self.matches: list[dict[str, Any]] = []
        self.script = list(script)
        self.watcher = watch.Watcher(
            options,
            self.read,
            now=clock.now,
            sleep=clock.sleep,
            emit=lambda event, _human: self.events.append(event),
            on_match=self.matches.append,
            wobble=lambda: 1.0,
        )

    def read(self) -> slots.SlotsPage:
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        return item  # type: ignore[no-any-return]

    @property
    def names(self) -> list[str]:
        return [e["event"] for e in self.events]


def options(**kwargs: Any) -> watch.WatchOptions:
    base: dict[str, Any] = {"nre": "N", "slot_filter": MO, "interval": INTERVAL, "duration": 86400}
    return watch.WatchOptions(**{**base, **kwargs})


def test_first_mode_stops_at_the_first_match(
    clock: Clock, pages: dict[str, slots.SlotsPage]
) -> None:
    h = Harness(clock, [pages["closed"], pages["none"], pages["a"]], options())
    found = h.watcher.run()
    assert [s.facility for s in found] == ["OSPEDALE BETA POLIAMBULATORI"]
    assert h.names == ["start", "poll", "poll", "poll", "match"]
    assert clock.slept == [INTERVAL, INTERVAL]
    assert len(h.matches) == 1
    poll = h.events[2]
    assert (poll["state"], poll["total"], poll["matches"]) == ("open", 3, 0)
    assert h.events[-1]["slots"][0]["date"] == "2026-11-06"


def test_no_match_before_the_time_limit(clock: Clock, pages: dict[str, slots.SlotsPage]) -> None:
    h = Harness(clock, [pages["closed"]], options(duration=1800))
    with pytest.raises(NoMatch) as err:
        h.watcher.run()
    assert err.value.exit_code == 6
    assert err.value.details["polls"] == 4  # at 0, 10, 20 and 30 minutes
    assert h.names[-1] == "end"
    assert not h.matches


def test_max_polls(clock: Clock, pages: dict[str, slots.SlotsPage]) -> None:
    h = Harness(clock, [pages["none"]], options(max_polls=2))
    with pytest.raises(NoMatch):
        h.watcher.run()
    assert h.watcher.polls == 2


def test_change_mode_reports_every_change_and_ends_ok(
    clock: Clock, pages: dict[str, slots.SlotsPage]
) -> None:
    script = [pages["none"], pages["a"], pages["a"], pages["b"], pages["none"], pages["b"]]
    h = Harness(clock, script, options(mode="change", max_polls=6))
    last = h.watcher.run()
    assert [s.facility for s in last] == ["CASA DI CURA GAMMA"]
    matches = [e for e in h.events if e["event"] == "match"]
    assert [(m["poll"], m["changed"]) for m in matches] == [(2, False), (4, True), (6, False)]
    assert h.names[-1] == "end"


def test_transient_errors_are_tolerated_then_fatal(
    clock: Clock, pages: dict[str, slots.SlotsPage]
) -> None:
    flaky = [NetworkError("down"), UpstreamError("HTTP 503"), pages["a"]]
    h = Harness(clock, flaky, options())
    assert h.watcher.run()
    assert h.names.count("error") == 2
    broken = Harness(clock, [NetworkError("down")], options())
    with pytest.raises(NetworkError):
        broken.watcher.run()
    assert broken.names.count("error") == watch.MAX_CONSECUTIVE_ERRORS


def test_session_expiry_stops_at_once(clock: Clock, pages: dict[str, slots.SlotsPage]) -> None:
    h = Harness(clock, [pages["none"], LoginRequired()], options())
    with pytest.raises(LoginRequired):
        h.watcher.run()
    assert h.names[-1] == "stopped"
    assert h.events[-1]["reason"] == "loginRequired"
    assert len(clock.slept) == 1


def test_a_page_nobody_understands_is_not_polled_forever(
    clock: Clock, pages: dict[str, slots.SlotsPage]
) -> None:
    h = Harness(clock, [pages["unknown"]], options())
    with pytest.raises(UpstreamError) as err:
        h.watcher.run()
    assert err.value.reason == "unexpectedPage"
    assert h.watcher.polls == watch.MAX_CONSECUTIVE_ERRORS


def test_a_good_page_resets_the_unknown_counter(
    clock: Clock, pages: dict[str, slots.SlotsPage]
) -> None:
    unknown = pages["unknown"]
    script = [unknown] * 4 + [pages["none"]] + [unknown] * 4 + [pages["a"]]
    assert Harness(clock, script, options()).watcher.run()


def test_other_expected_errors_are_re_raised_after_an_event(
    clock: Clock, pages: dict[str, slots.SlotsPage]
) -> None:
    h = Harness(clock, [SaniError("odd")], options())
    with pytest.raises(SaniError):
        h.watcher.run()
    assert h.names == ["start", "stopped"]


def test_jitter_stays_in_range() -> None:
    values = [watch.jitter() for _ in range(200)]
    assert all(0.85 <= v <= 1.15 for v in values)


def test_signature_ignores_order() -> None:
    page = slots.parse_slots_page(fixture_text("slots_step2.html"))
    assert watch._signature(page.slots) == watch._signature(list(reversed(page.slots)))
    assert watch._signature([]) == ()
