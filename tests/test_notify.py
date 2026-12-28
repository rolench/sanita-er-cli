"""Local notifications and the --exec hook."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from sanita_er_cli import notify
from sanita_er_cli.errors import ValidationError


def test_clean_removes_quotes_escapes_and_control_characters() -> None:
    dirty = 'Ospedale "X"\x1b[31m rosso\x07 \\ `rm -rf` $(id)'
    cleaned = notify.clean(dirty)
    for bad in ('"', "\x1b", "\x07", "\\", "`", "$"):
        assert bad not in cleaned
    assert "Ospedale" in cleaned
    assert len(notify.clean("x" * 1000)) == 200


def test_send_none_and_bell(capsys: pytest.CaptureFixture[str]) -> None:
    assert notify.send("none", "t", "b") == "none"
    assert capsys.readouterr().err == ""
    assert notify.send("bell", "t", "b") == "bell"
    assert "\a" in capsys.readouterr().err


def test_send_desktop_uses_notify_send(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(notify, "desktop_available", lambda: True)
    monkeypatch.setattr(notify.sys, "platform", "linux")
    monkeypatch.setattr(notify.subprocess, "run", lambda argv, **_k: calls.append(argv))
    assert notify.send("auto", "Free slot", 'a "quoted" body') == "desktop"
    assert calls == [["notify-send", "--", "Free slot", "a quoted body"]]
    # The link keeps the characters that are removed from received text.
    notify.send("auto", "Free slot", "x" * 500, link="https://example.org/a?b=C")
    assert calls[1][-1].endswith("x - https://example.org/a?b=C")


def test_auto_falls_back_to_the_bell(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(notify, "desktop_available", lambda: False)
    assert notify.send("auto", "t", "b") == "bell"
    assert "\a" in capsys.readouterr().err


def test_parse_command() -> None:
    assert notify.parse_command("echo 'a b' c") == ["echo", "a b", "c"]
    for bad in ("", "   ", "echo 'unterminated"):
        with pytest.raises(ValidationError):
            notify.parse_command(bad)


def test_parse_command_keeps_windows_backslashes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notify.sys, "platform", "win32")
    line = "C:\\Python\\python.exe -c \"print('a b')\" C:\\Users\\me\\out.json"
    assert notify.parse_command(line) == [
        "C:\\Python\\python.exe",
        "-c",
        "print('a b')",
        "C:\\Users\\me\\out.json",
    ]


def test_run_hook_passes_the_event_on_stdin(tmp_path: Path) -> None:
    out = tmp_path / "event.json"
    script = f"import sys; open({str(out)!r}, 'w').write(sys.stdin.read())"
    event: dict[str, Any] = {"event": "match", "count": 2}
    assert notify.run_hook([sys.executable, "-c", script], event) == 0
    assert json.loads(out.read_text()) == event


def test_run_hook_failures_do_not_raise(capsys: pytest.CaptureFixture[str]) -> None:
    assert notify.run_hook(["/definitely/not/here"], {}) == 127
    assert "--exec failed" in capsys.readouterr().err
    assert notify.run_hook([sys.executable, "-c", "raise SystemExit(3)"], {}) == 3
