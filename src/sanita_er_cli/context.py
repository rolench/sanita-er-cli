"""Shared state for commands: configuration, clock, HTTP, session store and the CUPWeb client."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import cached_property
from zoneinfo import ZoneInfo

from sanita_er_cli import config as cfg
from sanita_er_cli import validation
from sanita_er_cli.config import Config
from sanita_er_cli.cupweb import CupWeb
from sanita_er_cli.http import Http
from sanita_er_cli.output import Printer
from sanita_er_cli.session import SessionStore

ROME = ZoneInfo("Europe/Rome")


def rome_now() -> datetime:
    return datetime.now(ROME)


@dataclass
class AppContext:
    config: Config
    printer: Printer
    debug: bool = False
    env: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    clock: Callable[[], datetime] = rome_now
    sleep: Callable[[float], None] = time.sleep
    http: Http = field(default_factory=Http)

    def now(self) -> datetime:
        return self.clock()

    def today(self) -> date:
        return self.now().date()

    @cached_property
    def store(self) -> SessionStore:
        return SessionStore(cfg.session_path(self.env))

    @cached_property
    def cupweb(self) -> CupWeb:
        return CupWeb(self.http, self.store, self.now)

    @contextmanager
    def session(self, as_profile: str | None = None) -> Iterator[CupWeb]:
        """A CUPWeb client with the saved session, acting as ``as_profile`` if given.

        Cookies the server rotated are saved when the block ends without an error.
        """
        client = self.cupweb
        client.attach()
        if as_profile is not None:
            client.use_profile(validation.profile_index(as_profile))
        yield client
        client.persist()
