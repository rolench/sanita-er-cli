"""Shared state for commands: configuration, clock, session stores and the two clients."""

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
from sanita_er_cli.config import Config
from sanita_er_cli.cupweb import CupWeb
from sanita_er_cli.fse import Fse, TokenStore
from sanita_er_cli.http import Http
from sanita_er_cli.output import Printer
from sanita_er_cli.plans import PlanStore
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

    @cached_property
    def token_store(self) -> TokenStore:
        return TokenStore(cfg.fse_session_path(self.env))

    @cached_property
    def fse(self) -> Fse:
        return Fse(self.token_store, clock=lambda: self.now().timestamp(), sleep=self.sleep)

    @cached_property
    def plans(self) -> PlanStore:
        return PlanStore(cfg.plans_dir(self.env))

    @contextmanager
    def session(self, as_profile: str | None = None) -> Iterator[CupWeb]:
        """A CUPWeb client with the saved session, acting as ``as_profile`` (default: yourself).

        Cookies the server rotated are saved when the block ends without an error.
        """
        client = self.cupweb
        client.attach()
        client.use_person(as_profile)
        yield client
        client.persist()
