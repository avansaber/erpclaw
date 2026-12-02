"""The tool loader is on by default.

``parse_loader``: not set and empty both mean on; ``off`` turns it off
(the one-setting rollback); ``on`` is on; any other value refuses to
start (``StartupRefused``), as before.
"""
from __future__ import annotations

import pytest

from erpclaw_books_server.settings import StartupRefused, load, parse_loader


def test_loader_default_is_on_when_not_set_or_empty(monkeypatch):
    monkeypatch.delenv("ERPCLAW_BOOKS_LOADER", raising=False)
    assert load().loader is True
    assert parse_loader(None) is True
    for raw in ("", "  "):
        monkeypatch.setenv("ERPCLAW_BOOKS_LOADER", raw)
        assert load().loader is True, repr(raw)
        assert parse_loader(raw) is True, repr(raw)


def test_loader_on_is_on_and_off_is_the_rollback(monkeypatch):
    monkeypatch.setenv("ERPCLAW_BOOKS_LOADER", "on")
    assert load().loader is True
    assert parse_loader(" on ") is True
    monkeypatch.setenv("ERPCLAW_BOOKS_LOADER", "off")
    assert load().loader is False
    assert parse_loader("off") is False


def test_loader_refuses_any_other_value(monkeypatch):
    monkeypatch.setenv("ERPCLAW_BOOKS_LOADER", "yes")
    with pytest.raises(StartupRefused, match="ERPCLAW_BOOKS_LOADER"):
        load()
    with pytest.raises(StartupRefused, match="ERPCLAW_BOOKS_LOADER"):
        parse_loader("yes")
