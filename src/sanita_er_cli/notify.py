"""Local notifications and the optional ``--exec`` hook, used when ``watch`` finds a slot.

Nothing leaves the computer: no webhooks, no e-mail. Health data stays local; a user who wants
a message elsewhere can wire it up through ``--exec`` and take responsibility for that.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import sys
from typing import Any

from sanita_er_cli.errors import ValidationError
from sanita_er_cli.output import sanitize_terminal

_UNSAFE_RE = re.compile(r"[^\w\s.,:;()/'+-]")


def clean(text: str) -> str:
    """Printable text with no quotes or control characters, safe to put in a notification."""
    return _UNSAFE_RE.sub("", sanitize_terminal(text))[:200]


def desktop_available() -> bool:
    if sys.platform == "darwin":
        return shutil.which("osascript") is not None
    return shutil.which("notify-send") is not None


def send(mode: str, title: str, body: str, *, link: str = "") -> str:
    """Notify the user. Returns the method actually used: desktop, bell or none.

    ``link`` is shown as it is: pass only an address written in this code, never a received one.
    """
    if mode == "none":
        return "none"
    title, body = clean(title), clean(body)
    if link:
        body = f"{body} - {link}"
    if mode in {"auto", "desktop"} and desktop_available():
        if sys.platform == "darwin":  # pragma: no cover - macOS only
            script = f'display notification "{body}" with title "{title}"'
            subprocess.run(["osascript", "-e", script], check=False, timeout=10)  # noqa: S603, S607
        else:
            subprocess.run(["notify-send", "--", title, body], check=False, timeout=10)  # noqa: S603, S607
        return "desktop"
    sys.stderr.write("\a")
    sys.stderr.flush()
    return "bell"


def _split(command: str) -> list[str]:
    """Split a command line. Windows paths keep their backslashes (POSIX rules would eat them)."""
    if sys.platform == "win32":
        tokens = shlex.split(command, posix=False)
        return [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'" else t for t in tokens]
    return shlex.split(command)


def parse_command(command: str) -> list[str]:
    try:
        argv = _split(command)
    except ValueError as exc:
        raise ValidationError(f"Cannot parse --exec command: {exc}") from exc
    if not argv:
        raise ValidationError("--exec needs a command")
    return argv


def run_hook(argv: list[str], event: dict[str, Any]) -> int:
    """Run the user's command with the match event as JSON on its standard input."""
    try:
        result = subprocess.run(  # noqa: S603
            argv,
            input=json.dumps(event, ensure_ascii=False),
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        sys.stderr.write(f"--exec failed: {exc}\n")
        return 127
    return result.returncode
