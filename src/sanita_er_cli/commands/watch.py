"""``sanita-er watch``: poll the first free slots until one that fits shows up."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click

from sanita_er_cli import config as cfg
from sanita_er_cli import notify, validation, watch
from sanita_er_cli.commands._common import (
    build_filter,
    filter_options,
    pass_app,
    profile_option,
)
from sanita_er_cli.context import AppContext
from sanita_er_cli.errors import PolicyError


@click.command("watch")
@click.argument("nre")
@profile_option
@filter_options
@click.option(
    "--every",
    "interval",
    default=None,
    metavar="DURATION",
    help="Time between readings, e.g. 10m, 1h (never below 5m). Default: watch.interval or 10m.",
)
@click.option(
    "--for",
    "duration",
    default="24h",
    show_default=True,
    metavar="DURATION",
    help="Give up after this long, e.g. 8h, 3d.",
)
@click.option(
    "--max-polls", type=click.IntRange(min=1), default=None, help="Stop after N readings."
)
@click.option(
    "--mode",
    type=click.Choice(watch.MODES),
    default="first",
    show_default=True,
    help="first: stop at the first match. change: keep going and report every change.",
)
@click.option(
    "--notify",
    "notify_mode",
    type=click.Choice(cfg.NOTIFY_MODES),
    default=None,
    help="How to alert you on a match. Default: watch.notify or auto.",
)
@click.option(
    "--exec",
    "exec_cmd",
    default=None,
    metavar="COMMAND",
    help="Run COMMAND on a match; the match event is passed as JSON on its stdin.",
)
@click.option(
    "--log",
    "log_file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Append every event to FILE as NDJSON: a record of how availability evolves.",
)
@pass_app
def command(
    app: AppContext,
    nre: str,
    as_profile: str | None,
    provinces: tuple[str, ...],
    municipalities: tuple[str, ...],
    facilities: tuple[str, ...],
    before: str | None,
    within_target: bool,
    kind: str | None,
    interval: str | None,
    duration: str,
    max_polls: int | None,
    mode: str,
    notify_mode: str | None,
    exec_cmd: str | None,
    log_file: Path | None,
) -> None:
    """Check the slots of a prescription every few minutes until one matches the filters.

    \b
    Output is one JSON event per line (start, poll, match, error, end). Exit codes:
      0  a slot matched (in `change` mode: at least one match event)
      2  the session expired: sign in again, then restart
      6  nothing matched before --for ran out

    \b
    Polling is deliberately slow. It should also keep the CUPWeb idle timeout from firing,
    but sessions do end: then the run stops with exit code 2 and you sign in again.
    """
    code = validation.nre(nre)
    every = validation.parse_duration(interval or app.config.watch_interval)
    if every < validation.MIN_INTERVAL_SECONDS:
        raise PolicyError(
            f"Polling every {every}s is below the minimum of {validation.MIN_INTERVAL_SECONDS}s",
            hint="CUPWeb is shared by a whole region: use --every 5m or more.",
            reason="intervalTooShort",
        )
    total = validation.parse_duration(duration)
    slot_filter = build_filter(
        app, provinces, municipalities, facilities, before, within_target, kind
    )
    hook = notify.parse_command(exec_cmd) if exec_cmd is not None else None
    chosen_notify = notify_mode or app.config.notify
    options = watch.WatchOptions(
        nre=code,
        slot_filter=slot_filter,
        interval=every,
        duration=total,
        mode=mode,
        max_polls=max_polls,
    )

    def emit(event: dict[str, Any], human: str) -> None:
        app.printer.event(event, human)
        if log_file is not None:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with log_file.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")

    def on_match(event: dict[str, Any]) -> None:
        first = event["slots"][0]
        notify.send(
            chosen_notify,
            "CUPWeb: free slot",
            f"{event['count']} slot(s), first {first['date']} at {first['facility']}",
            link=event["bookingUrl"],
        )
        if hook:
            notify.run_hook(hook, event)

    with app.session(as_profile) as cupweb:
        watcher = watch.Watcher(
            options,
            lambda: _read(cupweb, code, as_profile),
            now=app.now,
            sleep=app.sleep,
            emit=emit,
            on_match=on_match,
        )
        watcher.run()


def _read(cupweb: Any, nre: str, as_profile: str | None) -> Any:
    # Another command may have switched person since the last reading: put it right first.
    cupweb.use_person(as_profile)
    page, _raw = cupweb.slots(nre)
    cupweb.persist()  # polling keeps the session alive: remember when it last answered
    return page


COMMANDS = [command]
