"""Locations of config, cache and state files, and the effective configuration."""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sanita_er_cli.errors import ValidationError

APP_DIR = "sanita-er-cli"

CONFIG_TEMPLATE = """\
# sanita-er-cli configuration. Every key is optional; environment variables override it.

[defaults]
# format = "auto"        # auto (table on a terminal, JSON otherwise) | json | ndjson | table
# provinces = ["MO"]     # default area for `slots` and `watch` (two-letter province codes)

[watch]
# interval = "10m"       # time between two readings (never below 5m)
# notify = "auto"        # auto | desktop | bell | none

[changes]
# enabled = false        # true lets `confirm` send real bookings and cancellations. This path has
#                        # never been tried on the real services: check the result on the website.
"""

NOTIFY_MODES = ("auto", "desktop", "bell", "none")


def _env_path(env: Mapping[str, str], var: str, xdg_var: str, fallback: str) -> Path:
    if env.get(var):
        return Path(env[var]).expanduser()
    base = env.get(xdg_var)
    root = Path(base).expanduser() if base else Path.home() / fallback
    return root / APP_DIR


def config_dir(env: Mapping[str, str] | None = None) -> Path:
    return _env_path(env or os.environ, "SANITA_ER_CONFIG_DIR", "XDG_CONFIG_HOME", ".config")


def state_dir(env: Mapping[str, str] | None = None) -> Path:
    return _env_path(env or os.environ, "SANITA_ER_STATE_DIR", "XDG_STATE_HOME", ".local/state")


def config_path(env: Mapping[str, str] | None = None) -> Path:
    env = env or os.environ
    if env.get("SANITA_ER_CONFIG"):
        return Path(env["SANITA_ER_CONFIG"]).expanduser()
    return config_dir(env) / "config.toml"


def session_path(env: Mapping[str, str] | None = None) -> Path:
    return state_dir(env) / "session.json"


def fse_session_path(env: Mapping[str, str] | None = None) -> Path:
    return state_dir(env) / "fse_session.json"


def plans_dir(env: Mapping[str, str] | None = None) -> Path:
    return state_dir(env) / "plans"


def browser_profile_dir(env: Mapping[str, str] | None = None) -> Path:
    return state_dir(env) / "chrome-profile"


@dataclass
class Config:
    defaults: dict[str, Any] = field(default_factory=dict)
    watch: dict[str, Any] = field(default_factory=dict)
    changes: dict[str, Any] = field(default_factory=dict)
    path: Path | None = None

    @property
    def provinces(self) -> list[str]:
        value = self.defaults.get("provinces") or []
        return [str(p).strip().upper() for p in value]

    @property
    def watch_interval(self) -> str:
        return str(self.watch.get("interval", "10m"))

    @property
    def notify(self) -> str:
        return str(self.watch.get("notify", "auto"))

    @property
    def changes_enabled(self) -> bool:
        return self.changes.get("enabled", False) is True


def load_config(env: Mapping[str, str] | None = None) -> Config:
    env = env or os.environ
    path = config_path(env)
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, OSError) as exc:
            raise ValidationError(
                f"Cannot read {path}: {exc}",
                hint="Fix the file or run `sanita-er config init --force`.",
            ) from exc
    defaults = dict(data.get("defaults") or {})
    watch = dict(data.get("watch") or {})
    # On purpose there is no environment variable for this: it must be a decision the person wrote
    # down, not something an agent can add in front of a command.
    changes = data.get("changes", {})
    if not isinstance(changes, dict) or not isinstance(changes.get("enabled", False), bool):
        raise ValidationError(
            f"Invalid [changes] section in {path}", hint="Write `enabled = true` or `false`."
        )
    if env.get("SANITA_ER_FORMAT"):
        defaults["format"] = env["SANITA_ER_FORMAT"]
    if env.get("SANITA_ER_PROVINCES"):
        defaults["provinces"] = [p for p in env["SANITA_ER_PROVINCES"].split(",") if p.strip()]
    if env.get("SANITA_ER_NOTIFY"):
        watch["notify"] = env["SANITA_ER_NOTIFY"]
    if str(watch.get("notify", "auto")) not in NOTIFY_MODES:
        raise ValidationError(
            f"Invalid notify mode {watch['notify']!r}",
            hint=f"Use one of {', '.join(NOTIFY_MODES)}.",
        )
    return Config(defaults=defaults, watch=watch, changes=dict(changes), path=path)


def write_private(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` creating parents, with ``0600`` permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    path.chmod(0o600)
