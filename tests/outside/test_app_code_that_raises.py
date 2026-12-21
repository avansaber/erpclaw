"""An approved app that passes its check and then raises from its own code stops the start."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "admission"))

from approved import _cleanup_modules, loading, plant_approval, plant_folder
from wheels import DISTRIBUTION, NAME

from erpclaw_books_server import app as app_mod
from erpclaw_books_server.settings import StartupRefused
from erpclaw_core import plugins

pytestmark = pytest.mark.postgres_only(reason="outside apps")

BROKE = "the app broke while it loaded"


def _raises_as_it_loads(members) -> None:
    members[f"{NAME}/__init__.py"] += f"\nraise RuntimeError({BROKE!r})\n".encode()


def test_an_app_whose_own_code_raises_while_it_loads_stops_the_start(
        engine, runtime_login, tmp_path, monkeypatch):
    root, _folder, fields, _private, _statement, _signature = plant_folder(
        tmp_path, monkeypatch, mutate=_raises_as_it_loads)
    plant_approval(engine, fields)
    empty = tmp_path / "none-approved"
    empty.mkdir()
    # A load with no app folder sets up a process of its own; the server's start then loads the approved one.
    with loading(monkeypatch, empty, runtime_login), monkeypatch.context() as mp:
        mp.setattr(plugins, "REGISTRY", plugins.Registry())
        mp.setattr(plugins, "_loaded", False)
        mp.setenv("ERPCLAW_APPROVED_APPS", str(root.resolve()))
        try:
            with pytest.raises(StartupRefused) as raised:
                app_mod.prepare(for_start=True)
            assert plugins._loaded is False
        finally:
            _cleanup_modules(root.resolve())
    assert f"entry point {NAME} ({DISTRIBUTION}) failed to load: RuntimeError: {BROKE}" in str(raised.value)
