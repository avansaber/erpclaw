"""tax_0004's PostgreSQL guard refuses a non-PostgreSQL server before reading anything."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from erpclaw_tax import compute


def _migration():
    path = Path(compute.__file__).parent / "migrations/versions/tax_0004_foreign_rows.py"
    spec = importlib.util.spec_from_file_location("tax_0004_guard_unit", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_upgrade_refuses_a_non_postgresql_server_before_reading_anything(monkeypatch):
    rev = _migration()
    reads = []

    def _read(*args, **kwargs):
        reads.append(args)
        raise AssertionError("upgrade read the books before the guard")

    bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"), execute=_read)
    monkeypatch.setattr(rev.op, "get_bind", lambda: bind)
    monkeypatch.setattr(rev.sa, "inspect", lambda *args, **kwargs: _read())
    with pytest.raises(RuntimeError, match="the books run on PostgreSQL only"):
        rev.upgrade()
    assert reads == []
