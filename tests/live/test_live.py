"""Contract tests against the real CUPWeb, anonymously (no login, no personal data).

Run with ``pytest -m live``. They check the assumptions the CLI makes about the site: where the
sign-in starts, that protected pages bounce visitors to the login, and how the public home looks.
A weekly workflow runs them, so a redesign shows up as an issue instead of as a silent failure.
"""

from __future__ import annotations

import pytest

from sanita_er_cli import cupweb as cw
from sanita_er_cli.http import BASE_URL, Http

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def http() -> Http:
    return Http()


def test_home_links_to_the_sign_in(http: Http) -> None:
    page = http.get(f"{BASE_URL}/main.htm")
    assert page.status == 200
    assert "startCWR.htm?contratto=SSN" in page.text
    assert cw.is_anonymous(page)


@pytest.mark.parametrize(
    "name",
    [
        "listaprenotazioni.htm",
        "prenotazioneSpecialistica.htm",
        "elencoPreliste.htm",
    ],
)
def test_protected_pages_send_visitors_to_the_login(http: Http, name: str) -> None:
    page = http.get(f"{BASE_URL}/{name}")
    assert page.visited("login.htm")
    assert cw.is_anonymous(page)
    assert "jsessionid" not in " ".join(page.chain).lower()


def test_the_public_waiting_time_portal_is_linked(http: Http) -> None:
    page = http.get(f"{BASE_URL}/main.htm")
    assert "tdaer.it" in page.text
