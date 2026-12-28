"""The polling engine behind ``sanita-er watch``.

It is deliberately free of I/O details (the reading, the clock, the sleep and the output are
passed in) so it can be tested without a network and without waiting.

Rules baked in, from the analysis of how CUPWeb behaves:

* slow polling (never below 5 minutes, with jitter): the portal is shared by a whole region;
* a session that stops being valid ends the run with exit code 2, never a retry loop;
* transient errors are tolerated a few times in a row, unrecognised pages too;
* every reading becomes an event, so the same output is a log of how availability evolves.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sanita_er_cli import slots
from sanita_er_cli.errors import (
    NetworkError,
    NoMatch,
    SaniError,
    UpstreamError,
)
from sanita_er_cli.slots import Slot, SlotFilter, SlotsPage

MAX_CONSECUTIVE_ERRORS = 5
MODES = ("first", "change")

Emit = Callable[[dict[str, Any], str], None]


@dataclass(frozen=True)
class WatchOptions:
    nre: str
    slot_filter: SlotFilter
    interval: int
    duration: int
    mode: str = "first"
    max_polls: int | None = None


def jitter() -> float:
    return random.uniform(0.85, 1.15)  # noqa: S311 - politeness, not security


def _signature(matches: list[Slot]) -> tuple[tuple[str, str, date], ...]:
    return tuple(sorted((s.facility, s.unit, s.on) for s in matches))


class Watcher:
    def __init__(
        self,
        options: WatchOptions,
        read: Callable[[], SlotsPage],
        *,
        now: Callable[[], datetime],
        sleep: Callable[[float], None],
        emit: Emit,
        on_match: Callable[[dict[str, Any]], None] | None = None,
        wobble: Callable[[], float] = jitter,
    ) -> None:
        self.options = options
        self.read = read
        self.now = now
        self.sleep = sleep
        self.emit = emit
        self.on_match = on_match
        self.wobble = wobble
        self.polls = 0
        self.matches_seen = 0

    # ------------------------------------------------------------------ events

    def _event(self, name: str, **fields: Any) -> dict[str, Any]:
        return {"event": name, "at": self.now().isoformat(timespec="seconds"), **fields}

    def _poll_event(self, page: SlotsPage, matches: list[Slot]) -> None:
        earliest = min((s.on for s in matches), default=None)
        data = self._event(
            "poll",
            poll=self.polls,
            state=page.state,
            total=len(page.slots),
            matches=len(matches),
            earliest=earliest.isoformat() if earliest else None,
        )
        human = (
            f"{data['at']}  #{self.polls}  {page.state}: {len(page.slots)} slots, "
            f"{len(matches)} matching" + (f", earliest {earliest}" if earliest else "")
        )
        self.emit(data, human)

    def _match_event(self, matches: list[Slot], today: date, *, changed: bool) -> dict[str, Any]:
        data = self._event(
            "match",
            poll=self.polls,
            changed=changed,
            count=len(matches),
            bookingUrl=slots.BOOKING_URL,
            slots=[s.to_dict(today) for s in sorted(matches, key=lambda s: (s.on, s.facility))],
        )
        lines = [f"{data['at']}  MATCH: {len(matches)} slot(s)"]
        lines += [
            f"    {s.on}  {s.facility} ({s.municipality or '?'} {s.province or ''})"
            for s in matches[:5]
        ]
        lines.append(f"    To book, on the website: {slots.BOOKING_URL}")
        self.emit(data, "\n".join(lines))
        return data

    # ------------------------------------------------------------------ loop

    def run(self) -> list[Slot]:
        """Poll until the stop condition. Returns the last matching slots (empty if none)."""
        opts = self.options
        started = self.now()
        errors = 0
        unknown = 0
        last_signature: tuple[tuple[str, str, date], ...] | None = None
        last_matches: list[Slot] = []
        self.emit(
            self._event("start", nre=opts.nre, interval=opts.interval, mode=opts.mode),
            f"Watching every ~{opts.interval // 60} min (mode {opts.mode}). Ctrl-C to stop.",
        )
        while True:
            self.polls += 1
            try:
                page = self.read()
            except (NetworkError, UpstreamError) as exc:
                errors += 1
                self.emit(
                    self._event("error", poll=self.polls, reason=exc.reason, message=exc.message),
                    f"{self.now():%Y-%m-%dT%H:%M:%S}  #{self.polls}  error: {exc.message}",
                )
                if errors >= MAX_CONSECUTIVE_ERRORS:
                    raise
            except SaniError as exc:
                self.emit(
                    self._event("stopped", reason=exc.reason, message=exc.message), exc.message
                )
                raise
            else:
                errors = 0
                today = self.now().date()
                matches = opts.slot_filter.apply(page, today)
                self._poll_event(page, matches)
                unknown = unknown + 1 if page.state == slots.STATE_UNKNOWN else 0
                if unknown >= MAX_CONSECUTIVE_ERRORS:
                    raise UpstreamError(
                        "CUPWeb keeps returning a page the CLI does not understand",
                        reason="unexpectedPage",
                        hint="CUPWeb may have changed: run `sanita-er doctor` and open an issue.",
                    )
                if matches:
                    signature = _signature(matches)
                    last_matches = matches
                    if opts.mode == "first" or signature != last_signature:
                        self.matches_seen += 1
                        event = self._match_event(
                            matches, today, changed=last_signature is not None
                        )
                        if self.on_match:
                            self.on_match(event)
                        last_signature = signature
                        if opts.mode == "first":
                            return matches
                else:
                    last_signature = None
            elapsed = (self.now() - started).total_seconds()
            if (opts.max_polls and self.polls >= opts.max_polls) or (
                elapsed + opts.interval > opts.duration
            ):
                break
            self.sleep(opts.interval * self.wobble())
        self.emit(
            self._event("end", polls=self.polls, matches=self.matches_seen),
            f"Done after {self.polls} readings, {self.matches_seen} match event(s).",
        )
        if not self.matches_seen:
            raise NoMatch(
                "No slot matched before the time limit",
                hint="Widen the area, raise --for, or ask the CUP: see `sanita-er info channels`.",
                details={"polls": self.polls},
            )
        return last_matches
