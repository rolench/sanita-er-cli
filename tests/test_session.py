"""The saved session: permissions, what may be shown, and what is required."""

from __future__ import annotations

import json
import stat
import sys

import pytest

from sanita_er_cli import session
from sanita_er_cli.errors import LoginRequired, ValidationError

from .conftest import SECRET_COOKIE, Clock


def test_save_is_private_and_describe_hides_values(signed_in: session.SessionStore) -> None:
    if sys.platform != "win32":
        assert stat.S_IMODE(signed_in.path.stat().st_mode) == 0o600
    described = session.describe(signed_in.load())
    assert described["cookies"] == ["JSESSIONID"]
    assert SECRET_COOKIE not in json.dumps(described)


def test_require_without_a_session(store: session.SessionStore, clock: Clock) -> None:
    with pytest.raises(LoginRequired) as err:
        store.require()
    assert err.value.exit_code == 2
    assert session.describe(None) == {"saved": False}
    store.new([{"name": "ROUTEID", "value": "x", "domain": "www.cupweb.it"}], clock.now())
    with pytest.raises(LoginRequired):  # no JSESSIONID: not a session
        store.require()


def test_round_trip_and_delete(signed_in: session.SessionStore) -> None:
    data = signed_in.require()
    assert data.profile == session.SELF
    assert data.validated_at == data.saved_at
    assert signed_in.delete() is True
    assert signed_in.delete() is False
    assert signed_in.load() is None


def test_corrupt_file_is_a_validation_error(store: session.SessionStore) -> None:
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{not json")
    with pytest.raises(ValidationError):
        store.load()
    store.path.write_text('{"cookies": 3}')
    with pytest.raises(ValidationError):
        store.load()
