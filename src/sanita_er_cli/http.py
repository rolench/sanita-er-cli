"""A small HTTP layer: honest User-Agent, timeouts, retries, host allowlist, visible redirects.

Every network call of the CLI goes through :class:`Http`. Redirects are followed by hand so each
hop is checked against the allowlist and so callers can tell that CUPWeb bounced them to its
login page. Session identifiers that CUPWeb adds to URLs (``;jsessionid=...``) are removed from
everything this module returns: they are credentials and must never reach output or logs.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse, urlunparse

import requests

from sanita_er_cli import __version__
from sanita_er_cli.errors import NetworkError, UpstreamError

SERVICE = "cupweb"
BASE_URL = "https://www.cupweb.it/cup_web_regionale"
USER_AGENT = (
    f"Mozilla/5.0 (compatible; sanita-er-cli/{__version__}; "
    "+https://github.com/lore2601/sanita-er-cli)"
)

# Hosts the CLI is allowed to talk to (and to be redirected to).
ALLOWED_HOSTS = ("cupweb.it",)
RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_REDIRECTS = 8
_PATH_PARAMS_RE = re.compile(r";[^/?#]*")


def host_allowed(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS)


def strip_path_params(url: str) -> str:
    """Remove ``;jsessionid=...`` style path parameters from a URL."""
    parsed = urlparse(url)
    return urlunparse(parsed._replace(path=_PATH_PARAMS_RE.sub("", parsed.path), params=""))


@dataclass(frozen=True)
class Page:
    """A fetched page: final URL, status, decoded text and every URL visited on the way."""

    url: str
    status: int
    text: str
    chain: tuple[str, ...]

    @property
    def path(self) -> str:
        return urlparse(self.url).path.rsplit("/", 1)[-1]

    def visited(self, name: str) -> bool:
        """True if any hop of the redirect chain was the page called ``name`` (``login.htm``)."""
        return any(urlparse(u).path.rsplit("/", 1)[-1] == name for u in self.chain)


class Http:
    """``requests`` wrapper with retries, an allowlist and manual, checked redirects."""

    def __init__(
        self,
        *,
        timeout: float = 20.0,
        retries: int = 2,
        backoff: float = 0.6,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.timeout = timeout
        self.retries = retries
        self.backoff = backoff
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self._sleep = sleep

    # ------------------------------------------------------------------ cookies

    def set_cookies(self, cookies: list[dict[str, object]]) -> None:
        for cookie in cookies:
            self.session.cookies.set(
                str(cookie["name"]),
                str(cookie["value"]),
                domain=str(cookie.get("domain") or "www.cupweb.it"),
                path=str(cookie.get("path") or "/"),
            )

    def export_cookies(self) -> list[dict[str, object]]:
        return [
            {"name": c.name, "value": c.value or "", "domain": c.domain, "path": c.path}
            for c in self.session.cookies
            if host_allowed(f"https://{c.domain.lstrip('.')}/")
        ]

    # ------------------------------------------------------------------ requests

    def request(
        self,
        method: str,
        url: str,
        *,
        data: Mapping[str, str] | None = None,
        retry: bool = True,
    ) -> Page:
        attempts = (self.retries if retry else 0) + 1
        last: Exception | None = None
        for attempt in range(attempts):
            try:
                page, status = self._follow(method, url, data)
            except requests.RequestException as exc:
                last = exc
            else:
                if status not in RETRY_STATUS or attempt == attempts - 1:
                    return self._check(page)
                last = None
            if attempt < attempts - 1:
                self._sleep(self.backoff * (2**attempt))
        raise NetworkError(
            f"Could not reach CUPWeb: {last}",
            hint="Check your internet connection and retry.",
            details={"service": SERVICE},
        )

    def get(self, url: str) -> Page:
        return self.request("GET", url)

    def post(self, url: str, data: Mapping[str, str]) -> Page:
        return self.request("POST", url, data=data)

    def _follow(self, method: str, url: str, data: Mapping[str, str] | None) -> tuple[Page, int]:
        chain: list[str] = []
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            if not host_allowed(current):
                raise UpstreamError(
                    f"Refusing to contact {urlparse(current).hostname!r}",
                    reason="hostNotAllowed",
                )
            chain.append(strip_path_params(current))
            response = self.session.request(
                method, current, data=data, timeout=self.timeout, allow_redirects=False
            )
            location = response.headers.get("Location")
            if response.status_code in {301, 302, 303, 307, 308} and location:
                current = strip_path_params(urljoin(current, location))
                if response.status_code in {301, 302, 303}:
                    method, data = "GET", None
                continue
            page = Page(
                url=chain[-1],
                status=response.status_code,
                text=response.text,
                chain=tuple(chain),
            )
            return page, response.status_code
        raise UpstreamError("Too many redirects from CUPWeb", reason="redirectLoop")

    @staticmethod
    def _check(page: Page) -> Page:
        if page.status >= 400:
            hint = "Retry later." if page.status >= 500 else None
            if page.status == 403:
                hint = "CUPWeb refused the request (HTTP 403). Do not retry in a loop."
            raise UpstreamError(
                f"CUPWeb answered HTTP {page.status}", http_status=page.status, hint=hint
            )
        return page
