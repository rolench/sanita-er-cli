"""``sanita-er mcp``: serve the CLI as an MCP server, over stdio or HTTP."""

from __future__ import annotations

import sys
from pathlib import Path

import click

from sanita_er_cli import __version__, config, mcp_server, mcp_tools
from sanita_er_cli.commands._common import pass_app
from sanita_er_cli.context import AppContext
from sanita_er_cli.errors import SetupError, ValidationError
from sanita_er_cli.output import info


@click.command("mcp")
@click.option(
    "--timeout",
    type=click.IntRange(min=1),
    default=120,
    show_default=True,
    help="Seconds before a tool call is stopped.",
)
@click.option("--http", "over_http", is_flag=True, help="Serve over HTTP instead of stdio.")
@click.option(
    "--host",
    default="127.0.0.1",
    show_default=True,
    help="With --http: address to listen on. Others than localhost need authentication.",
)
@click.option(
    "--port",
    type=click.IntRange(1, 65535),
    default=8000,
    show_default=True,
    help="With --http: port to listen on.",
)
@click.option("--list-tools", is_flag=True, help="Print the tools as JSON and exit.")
@pass_app
@click.pass_context
def command(
    ctx: click.Context,
    app: AppContext,
    timeout: int,
    over_http: bool,
    host: str,
    port: int,
    list_tools: bool,
) -> None:
    """Run as an MCP server, for Claude, Codex, Antigravity and other MCP clients.

    By default the client starts this command by itself and talks to it over stdio: see
    the README. Needs the `mcp` extra: pipx install
    "sanita-er-cli[browser,mcp] @ git+https://github.com/rolench/sanita-er-cli@mcp".

    No tool changes data: those that prepare a booking or another change return a plan, and only
    `sanita-er confirm CODE`, run by the person in a terminal, carries it out.

    With --http it serves on http://HOST:PORT/mcp, for a remote server.
    Needs the `remote` extra. Authentication is set with SANITA_ER_MCP_* variables. In this mode the
    credentials stored on the server are never used, and only public information is offered.
    """
    root = ctx.find_root().command
    if list_tools:
        hidden = mcp_tools.REMOTE.local_only if over_http else ()
        tools = [t for t in mcp_tools.TOOLS if t.command not in hidden]
        catalog = mcp_server.tool_catalog(root, tools)
        app.printer.item({"tools": catalog})
        return
    try:
        dispatcher = mcp_server.Dispatcher(
            root,
            mcp_tools.TOOLS,
            # Remote callers share no session: each brings their own credentials, or none.
            serial_reads=mcp_tools.SERIAL_READS and not over_http,
            timeout=timeout,
            remote=mcp_tools.REMOTE if over_http else None,
            remote_settings={"SANITA_ER_CONFIG": str(config.config_path(app.env))},
        )
        if over_http:
            from sanita_er_cli import mcp_http
        else:
            # The client decides the current folder: downloads need a place the user can find.
            dispatcher.env.setdefault("SANITA_ER_DOWNLOAD_DIR", str(Path.home() / "sanita-er"))
            server = mcp_server.build_server(
                dispatcher, version=__version__, instructions=mcp_tools.INSTRUCTIONS
            )
    except ImportError as exc:
        extra = "remote" if over_http else "mcp"
        raise SetupError(
            f"This mode needs the optional '{extra}' dependencies",
            hint="Install the extra: pipx install --force "
            f"'sanita-er-cli[browser,{extra}] @ git+https://github.com/rolench/sanita-er-cli@mcp'",
            reason="missingDependency",
        ) from exc
    if over_http:
        try:
            settings = mcp_http.RemoteSettings.from_env(app.env)
            mcp_http.check_exposure(settings, host, mcp_tools.REMOTE)
        except mcp_http.RemoteConfigError as exc:
            raise ValidationError(
                str(exc), hint="See `sanita-er mcp --help`.", reason="unsafeOrInvalidSetup"
            ) from exc
        mcp_http.serve_http(
            dispatcher,
            settings,
            version=__version__,
            instructions=mcp_tools.INSTRUCTIONS,
            host=host,
            port=port,
        )
        return
    if sys.stdin.isatty():
        info("Waiting for an MCP client on stdin (Ctrl-C to stop). See the README.")
    mcp_server.serve(server)


COMMANDS = [command]
