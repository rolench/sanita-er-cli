"""The FSE (Fascicolo Sanitario Elettronico) client: tokens, refresh and a closed list of calls.

Every call is an entry of :data:`OPERATIONS`, which says where it goes and whether it only reads.
The class is written by hand because the HTTP verb does not tell: the FSE has ``POST`` calls that
only search and ``GET`` calls that change data. Whatever is not in the table cannot be called.

The tokens are credentials: they go to one host only, are stored ``0600`` and are never printed.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

import requests

from sanita_er_cli.config import write_private
from sanita_er_cli.errors import (
    LoginRequired,
    NetworkError,
    PolicyError,
    UpstreamError,
    ValidationError,
)
from sanita_er_cli.http import RETRY_STATUS, USER_AGENT

HOST = "https://www.fascicolo-sanitario.it"
LOGIN_ENTRY = f"{HOST}/fse20/"
FSE_API = "/api/fse-api/api"
CUP_API = "/api/cup-api/api/v1"
CUP_PUBLIC_API = "/api/cup-api/public/api/v1"
APP_ID = "FSEWEB"
APP_VERSION = "0.1.57"
SERVICE = "fse"
# Renew the access token (ten minutes long) when less than this is left.
REFRESH_MARGIN_SECONDS = 45
# A renewal takes less than a minute: an older lock was left behind by a killed process.
STALE_LOCK_SECONDS = 120
_LOGIN_HINT = "Run `sanita-er auth login` and sign in with SPID or CIE."
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._:-]{1,120}$")


@dataclass(frozen=True)
class Operation:
    method: str
    path: str
    write: bool = False
    # Whether the web app sends the X-User-Cf header (the person the answer is about).
    person: bool = True


OPERATIONS: dict[str, Operation] = {
    # documents
    "documents.menu": Operation("GET", f"{FSE_API}/menu/elenco"),
    "documents.list": Operation("GET", f"{FSE_API}/documenti/elenco"),
    "documents.tags": Operation("GET", f"{FSE_API}/documenti/tags"),
    "documents.show": Operation("GET", f"{FSE_API}/documenti/{{id}}"),
    "documents.file": Operation("GET", f"{FSE_API}/documenti/file"),
    "documents.exports": Operation("GET", f"{FSE_API}/documenti/storicoScarichiMassivi"),
    "documents.export_file": Operation("GET", f"{FSE_API}/documenti/scaricoMassivo"),
    "documents.request_export": Operation(
        "POST", f"{FSE_API}/documenti/prenotazioneScaricoMassivo", write=True
    ),
    "documents.attributes": Operation("POST", f"{FSE_API}/documenti/modificaAttributi", write=True),
    "documents.note": Operation("PUT", f"{FSE_API}/documenti/{{id}}/note", write=True),
    # person
    "profile.show": Operation("GET", f"{FSE_API}/profilo/datiAssistito"),
    "profile.people": Operation("GET", f"{FSE_API}/profilo/tutelati"),
    "profile.features": Operation("GET", f"{FSE_API}/profilo/elencoFunzionalitaAccessibili"),
    "notifications.settings": Operation("GET", f"{FSE_API}/notifiche/elencoNotificheConfigurabili"),
    "activity.list": Operation("GET", f"{FSE_API}/notifiche/elencoOperazioni"),
    "payments.list": Operation("GET", f"{FSE_API}/pagamenti"),
    "payments.receipt": Operation("POST", f"{FSE_API}/pagamenti/ricevuta", person=False),
    # bookings: searches (POST, but they only read)
    "cup.authorities": Operation("POST", f"{CUP_PUBLIC_API}/aziende", person=False),
    "cup.first_slots": Operation("POST", f"{CUP_API}/primedisponibilita", person=False),
    "cup.slots": Operation("POST", f"{CUP_API}/disponibilita", person=False),
    "cup.prescriptions": Operation("GET", f"{CUP_API}/assistiti/impegnative"),
    "cup.bookings": Operation("GET", f"{CUP_API}/assistiti/prenotazioni"),
    "cup.waitlists": Operation("GET", f"{CUP_API}/assistiti/preliste"),
    "cup.booking_document": Operation("GET", f"{CUP_API}/prenotazioni/{{id}}/documento"),
    "cup.waitlist_document": Operation("GET", f"{CUP_API}/preliste/{{id}}/documento"),
    # bookings: changes
    "cup.book": Operation("POST", f"{CUP_API}/prenotazioni", write=True, person=False),
    "cup.cancel": Operation("DELETE", f"{CUP_API}/prenotazioni/{{id}}/annulla", write=True),
    "cup.waitlist_join": Operation("POST", f"{CUP_API}/preliste", write=True, person=False),
    "cup.waitlist_leave": Operation("DELETE", f"{CUP_API}/preliste/{{id}}/annulla", write=True),
}


def expires_at(token: str) -> float:
    """The ``exp`` claim of a token, or 0 if it cannot be read (then it is treated as expired)."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return float(claims["exp"])
    except (IndexError, ValueError, KeyError, TypeError):
        return 0.0


@dataclass
class Tokens:
    access: str
    refresh: str
    fiscal_code: str
    device_id: str
    tab_id: str
    saved_at: str

    @classmethod
    def from_browser(cls, raw: Mapping[str, Any], now: datetime) -> Tokens:
        return cls(
            access=str(raw["access"]),
            refresh=str(raw["refresh"]),
            fiscal_code=str(raw["cf"]).upper(),
            device_id=str(raw.get("device") or ""),
            tab_id=str(raw.get("tab") or ""),
            saved_at=now.isoformat(timespec="seconds"),
        )


class TokenStore:
    """The tokens on disk: ``0600``, replaced atomically, with a lock around each renewal."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> Tokens | None:
        if not self.path.is_file():
            return None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return Tokens(
                access=str(raw["accessToken"]),
                refresh=str(raw["refreshToken"]),
                fiscal_code=str(raw["fiscalCode"]),
                device_id=str(raw.get("deviceId") or ""),
                tab_id=str(raw.get("tabId") or ""),
                saved_at=str(raw.get("savedAt") or ""),
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValidationError(
                "Cannot read the saved FSE session",
                hint="Run `sanita-er auth logout` and sign in again.",
            ) from exc

    def save(self, tokens: Tokens) -> None:
        payload = {
            "version": 1,
            "savedAt": tokens.saved_at,
            "accessToken": tokens.access,
            "refreshToken": tokens.refresh,
            "fiscalCode": tokens.fiscal_code,
            "deviceId": tokens.device_id,
            "tabId": tokens.tab_id,
        }
        temporary = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        write_private(temporary, json.dumps(payload))
        temporary.replace(self.path)

    def delete(self) -> bool:
        existed = self.path.exists()
        self.path.unlink(missing_ok=True)
        return existed

    @contextlib.contextmanager
    def lock(self, timeout: float = 60.0) -> Iterator[None]:
        """One renewal at a time: a refresh token works once, so two commands must not race."""
        lock_path = self.path.with_name(self.path.name + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + timeout
        while True:
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                break
            except FileExistsError:
                with contextlib.suppress(OSError):
                    if time.time() - lock_path.stat().st_mtime > STALE_LOCK_SECONDS:
                        lock_path.unlink()  # left behind by a killed process
                        continue
                if time.monotonic() > deadline:
                    raise UpstreamError(
                        "Another sanita-er command is renewing the session",
                        service=SERVICE,
                        reason="sessionBusy",
                        hint="Retry in a few seconds.",
                    ) from None
                time.sleep(0.1)
        try:
            yield
        finally:
            os.close(fd)
            lock_path.unlink(missing_ok=True)


@dataclass(frozen=True)
class Download:
    content: bytes
    filename: str | None
    content_type: str


def _message(data: Any) -> str | None:
    """The explanation the FSE puts in an error answer, whichever of its shapes it used."""
    if not isinstance(data, dict):
        return None
    response = data.get("response")
    sources = [data, response] if isinstance(response, dict) else [data]
    for source in sources:
        for key in ("errors", "messaggio"):
            entries = source.get(key)
            if isinstance(entries, list) and entries and isinstance(entries[0], dict):
                text = str(entries[0].get("descrizione") or "").strip()
                if text:
                    return text
    return None


class Fse:
    def __init__(
        self,
        store: TokenStore,
        *,
        session: requests.Session | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        timeout: tuple[float, float] = (6.0, 45.0),
    ) -> None:
        self.store = store
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self._clock = clock
        self._sleep = sleep
        self.timeout = timeout
        self._tokens: Tokens | None = None

    # ------------------------------------------------------------------ session

    @property
    def tokens(self) -> Tokens:
        if self._tokens is None:
            self._tokens = self.store.load()
        if self._tokens is None:
            raise LoginRequired("You are not signed in to the FSE", hint=_LOGIN_HINT)
        return self._tokens

    def _fresh(self, tokens: Tokens) -> bool:
        return expires_at(tokens.access) - self._clock() > REFRESH_MARGIN_SECONDS

    def renew(self, *, force: bool = False) -> None:
        """Exchange the refresh token. The new pair is on disk before anything else happens."""
        before = self.tokens
        with self.store.lock():
            current = self.store.load() or before
            if current.access != before.access and self._fresh(current):
                self._tokens = current  # another command has just done it
                return
            if not force and self._fresh(current):
                self._tokens = current
                return
            if expires_at(current.refresh) <= self._clock():
                raise self._expired()
            headers = self._headers(current, None)
            headers["X-Refresh"] = current.refresh
            try:
                response = self.session.get(
                    f"{HOST}{FSE_API}/authentication/refresh",
                    headers=headers,
                    timeout=self.timeout,
                    allow_redirects=False,
                )
            except requests.RequestException as exc:
                raise self._unreachable(exc) from exc
            if response.status_code in {400, 401, 403}:
                raise self._expired()
            try:
                data = response.json()
                current.access = str(data["accessToken"])
                current.refresh = str(data["refreshToken"])
            except (ValueError, KeyError, TypeError) as exc:
                raise UpstreamError(
                    "The FSE did not renew the session",
                    service=SERVICE,
                    http_status=response.status_code,
                    hint="Retry; if it persists, run `sanita-er auth login`.",
                ) from exc
            self.store.save(current)
            self._tokens = current

    @staticmethod
    def _expired() -> LoginRequired:
        return LoginRequired(
            "Your FSE session has expired (it lasts one hour from the sign-in)",
            hint=_LOGIN_HINT,
            details={"service": SERVICE},
        )

    @staticmethod
    def _unreachable(exc: Exception) -> NetworkError:
        return NetworkError(
            f"Could not reach the FSE: {type(exc).__name__}",
            hint="Check your internet connection and retry.",
            details={"service": SERVICE},
        )

    @staticmethod
    def _headers(tokens: Tokens, person: str | None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {tokens.access}",
            "Accept": "application/json, */*",
            "Accept-Language": "it",
            "X-App-Id": APP_ID,
            "X-App-Version": APP_VERSION,
        }
        if tokens.device_id:
            headers["X-Client-Id"] = tokens.device_id
        if tokens.tab_id:
            headers["X-Tab-Id"] = tokens.tab_id
        if person:
            headers["X-User-Cf"] = person
        return headers

    # ------------------------------------------------------------------ calls

    def _send(
        self,
        name: str,
        person: str | None,
        path: Mapping[str, str],
        params: Mapping[str, Any] | None,
        body: Any,
        confirmed: bool,
        headers: Mapping[str, str] | None,
    ) -> requests.Response:
        operation = OPERATIONS.get(name)
        if operation is None:
            raise PolicyError(f"{name!r} is not an allowed FSE operation")
        if operation.write and not confirmed:
            raise PolicyError(f"{name!r} changes data and needs a confirmed plan")
        for value in path.values():
            if not _SEGMENT_RE.match(value) or set(value) <= {"."}:
                raise ValidationError(f"Invalid identifier {value!r}")
        url = HOST + operation.path.format(**{k: quote(v, safe="") for k, v in path.items()})
        if not self._fresh(self.tokens):
            self.renew()
        attempts = 1 if operation.write else 3
        renewed = False
        attempt = 0
        while True:
            attempt += 1
            sent = self._headers(self.tokens, (person or self.tokens.fiscal_code))
            if not operation.person:
                sent.pop("X-User-Cf")
            sent.update(headers or {})
            try:
                response = self.session.request(
                    operation.method,
                    url,
                    params=params,
                    json=body,
                    headers=sent,
                    timeout=self.timeout,
                    allow_redirects=False,
                )
            except requests.RequestException as exc:
                if operation.write:
                    raise self._uncertain(type(exc).__name__) from exc
                if attempt >= attempts:
                    raise self._unreachable(exc) from exc
            else:
                if response.status_code == 401 and not renewed and not operation.write:
                    renewed = True
                    attempt -= 1
                    self.renew(force=True)
                    continue
                if operation.write and response.status_code >= 500:
                    raise self._uncertain(f"HTTP {response.status_code}")
                if response.status_code not in RETRY_STATUS or attempt >= attempts:
                    return self._check(response)
            self._sleep(0.6 * 2 ** (attempt - 1))

    @staticmethod
    def _uncertain(what: str) -> UpstreamError:
        return UpstreamError(
            f"The request was sent but its outcome is unknown ({what})",
            service=SERVICE,
            reason="outcomeUnknown",
            hint="Do NOT repeat it. Check `sanita-er bookings list` or the website first.",
        )

    def _check(self, response: requests.Response) -> requests.Response:
        if response.status_code == 401:
            raise self._expired()
        if response.status_code >= 300:
            try:
                explanation = _message(response.json())
            except ValueError:
                explanation = None
            raise UpstreamError(
                explanation or f"The FSE answered HTTP {response.status_code}",
                service=SERVICE,
                http_status=response.status_code,
            )
        return response

    def call(
        self,
        name: str,
        *,
        person: str | None = None,
        path: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        body: Any = None,
        confirmed: bool = False,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Run an operation that answers JSON. ``person`` is a fiscal code already resolved."""
        response = self._send(name, person, path or {}, params, body, confirmed, headers)
        try:
            data = response.json()
        except ValueError as exc:
            raise UpstreamError(
                "The FSE answered with something that is not JSON",
                service=SERVICE,
                reason="unexpectedPage",
                http_status=response.status_code,
            ) from exc
        if not isinstance(data, dict):
            raise UpstreamError("Unexpected answer from the FSE", service=SERVICE)
        outcome = data.get("response")
        if isinstance(outcome, dict) and outcome.get("success") is False:
            raise UpstreamError(
                _message(data) or "The FSE refused the request",
                service=SERVICE,
                reason="refused",
            )
        return data

    def download(
        self,
        name: str,
        *,
        person: str | None = None,
        path: Mapping[str, str] | None = None,
        params: Mapping[str, Any] | None = None,
        body: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> Download:
        """A file, sent either as is or as base64 inside JSON (the FSE does both)."""
        response = self._send(name, person, path or {}, params, body, False, headers)
        content_type = response.headers.get("Content-Type", "").split(";")[0].strip()
        if content_type != "application/json":
            return Download(
                response.content,
                _disposition_name(response.headers.get("Content-Disposition", "")),
                content_type,
            )
        try:
            data = response.json()
            entry = data.get("file") or data.get("result") or {}
            content = base64.b64decode(entry["bytes"], validate=True)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            data = None
            with contextlib.suppress(ValueError):
                data = response.json()
            raise UpstreamError(
                _message(data) or "The FSE did not return the file",
                service=SERVICE,
                reason="noFile",
            ) from exc
        return Download(content, entry.get("filename"), str(entry.get("contentType") or ""))


def _disposition_name(header: str) -> str | None:
    match = re.search(r'filename="?([^";]+)"?', header)
    return match.group(1).strip() if match else None


def link_params(link: str) -> tuple[str, dict[str, str]]:
    """Path and query of a link found in an answer. It is only parsed, never followed as is."""
    parts = urlsplit(link)
    return parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}
