"""Root command group, global options and the error-handling entry point."""

from __future__ import annotations

import os
import sys
import time
import traceback
from collections.abc import Sequence

import click

from sanita_er_cli import __version__
from sanita_er_cli.config import load_config
from sanita_er_cli.context import AppContext, rome_now
from sanita_er_cli.errors import ExitCode, SaniError, ValidationError
from sanita_er_cli.output import FORMATS, Printer, print_error

_state = {"format": "auto", "debug": False}

CONTEXT_SETTINGS = {"help_option_names": ["-h", "--help"], "max_content_width": 100}


@click.group(context_settings=CONTEXT_SETTINGS)
@click.option(
    "-f",
    "--format",
    "fmt",
    type=click.Choice(FORMATS),
    default=None,
    help="Output format. 'auto' = table on a terminal, JSON otherwise.  [env: SANITA_ER_FORMAT]",
)
@click.option(
    "--fields",
    default=None,
    metavar="LIST",
    help="Comma-separated fields to keep, dotted paths allowed (e.g. facility,date).",
)
@click.option("--debug", is_flag=True, help="Show tracebacks for unexpected errors.")
@click.version_option(__version__, "-V", "--version", prog_name="sanita-er")
@click.pass_context
def cli(ctx: click.Context, fmt: str | None, fields: str | None, debug: bool) -> None:
    """sanita-er: the Emilia-Romagna health portals (FSE, CUPWeb) for humans and AI agents.

    Documents, prescriptions, free slots, appointments, payments: yours and of whoever delegated
    you. Whatever changes data is only prepared, and sent by `confirm CODE`.

    \b
    Output is JSON when stdout is not a terminal. Errors are JSON objects on
    stderr. Exit codes: 0 ok, 1 service or network error, 2 setup needed (sign in
    again), 3 invalid input, 4 blocked by a safety rule, 5 internal error,
    6 `watch` found nothing before its time limit.

    \b
    Try:  sanita-er auth login
          sanita-er documents list -c REFERTI
          sanita-er prescriptions list --as "NAME"
          sanita-er slots 080A0XXXXXXXXXX --authority all
          sanita-er watch 080A0XXXXXXXXXX --province MO --every 10m
    """
    _state["debug"] = debug
    env = dict(os.environ)
    config = load_config(env)
    chosen = fmt or env.get("SANITA_ER_FORMAT") or str(config.defaults.get("format", "auto"))
    if chosen not in FORMATS:
        raise ValidationError(f"Invalid format {chosen!r}", hint=f"Use one of {', '.join(FORMATS)}")
    _state["format"] = chosen
    field_list = [f.strip() for f in fields.split(",") if f.strip()] if fields else []
    ctx.obj = AppContext(
        config=config,
        printer=Printer(chosen, field_list),
        debug=debug,
        env=env,
        clock=lambda: rome_now(),  # looked up at call time so tests can freeze it
        sleep=lambda seconds: time.sleep(seconds),  # same, so tests can skip the waiting
    )


def _register() -> None:
    from sanita_er_cli.commands import (
        account,
        auth,
        bookings,
        cau,
        changes,
        config_cmd,
        doctor,
        documents,
        emergency,
        info,
        mcp_cmd,
        schema,
        slots,
        watch,
    )

    for module in (
        auth,
        documents,
        account,
        bookings,
        slots,
        watch,
        changes,
        info,
        emergency,
        cau,
        config_cmd,
        doctor,
        mcp_cmd,
        schema,
    ):
        for command in module.COMMANDS:
            cli.add_command(command)


_register()


def run(argv: Sequence[str] | None = None) -> int:
    """Invoke the CLI and translate every failure into an exit code."""
    try:
        result = cli.main(
            args=list(argv) if argv is not None else None,
            prog_name="sanita-er",
            standalone_mode=False,
        )
        return int(result) if isinstance(result, int) else int(ExitCode.OK)
    except click.exceptions.Exit as exc:
        return int(exc.exit_code)
    except click.exceptions.Abort:
        print_error(
            {"error": {"exitCode": 130, "reason": "aborted", "message": "Aborted"}},
            str(_state["format"]),
        )
        return 130
    except click.UsageError as exc:
        no_args = getattr(click.exceptions, "NoArgsIsHelpError", None)
        if no_args is not None and isinstance(exc, no_args):
            exc.show()
            return int(ExitCode.OK)
        if sys.stderr.isatty():
            exc.show()
        else:
            err = ValidationError(exc.format_message(), hint="Run the command with --help.")
            print_error(err.to_dict(), "json")
        return int(ExitCode.VALIDATION)
    except SaniError as exc:
        print_error(exc.to_dict(), str(_state["format"]))
        return int(exc.exit_code)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        if _state["debug"]:
            traceback.print_exc()
        payload = {
            "error": {
                "exitCode": int(ExitCode.INTERNAL),
                "reason": "internal",
                "message": f"{type(exc).__name__}: {exc}",
                "hint": "Re-run with --debug for a traceback and report it as a bug.",
            }
        }
        print_error(payload, str(_state["format"]))
        return int(ExitCode.INTERNAL)
