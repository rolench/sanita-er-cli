"""``sanita-er mcp``: serve the CLI as an MCP server over stdio."""

from __future__ import annotations

import sys

import click

from sanita_er_cli import __version__, mcp_server, mcp_tools
from sanita_er_cli.commands._common import pass_app
from sanita_er_cli.context import AppContext
from sanita_er_cli.errors import SetupError
from sanita_er_cli.output import info


@click.command("mcp")
@click.option(
    "--timeout",
    type=click.IntRange(min=1),
    default=120,
    show_default=True,
    help="Seconds before a tool call is stopped.",
)
@click.option("--list-tools", is_flag=True, help="Print the tools as JSON and exit.")
@pass_app
@click.pass_context
def command(ctx: click.Context, app: AppContext, timeout: int, list_tools: bool) -> None:
    """Run as an MCP server (stdio), for Claude, Codex, Antigravity and other MCP clients.

    The client starts this command by itself: see docs/mcp.md for how to connect each one.
    Needs the `mcp` extra: pipx install "sanita-er-cli[browser,mcp] @ git+https://github.com/lore2601/sanita-er-cli".
    """
    root = ctx.find_root().command
    if list_tools:
        app.printer.item({"tools": mcp_server.tool_catalog(root, mcp_tools.TOOLS)})
        return
    try:
        server = mcp_server.build_server(
            root,
            mcp_tools.TOOLS,
            version=__version__,
            instructions=mcp_tools.INSTRUCTIONS,
            serial_reads=mcp_tools.SERIAL_READS,
            timeout=timeout,
        )
    except ImportError as exc:
        raise SetupError(
            "MCP mode needs the optional 'mcp' package",
            hint="Install the extra: pipx install --force 'sanita-er-cli[browser,mcp] @ git+https://github.com/lore2601/sanita-er-cli'",
            reason="missingDependency",
        ) from exc
    if sys.stdin.isatty():
        info("Waiting for an MCP client on stdin (Ctrl-C to stop). See the README.")
    mcp_server.serve(server)


COMMANDS = [command]
