"""Number series come from the manifests' declarations: next_number refuses a
series that no loaded plugin declares, before it takes a number."""
from __future__ import annotations

from datetime import date

import pytest
import service_plugins as sp
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import Plugin, load_plugins


def test_next_number_refuses_an_undeclared_series_and_takes_no_number(base_books):
    load_plugins()
    with base_books.begin() as conn:
        ctx = company_ctx(conn)
        before = conn.execute(select(m.number_series)).all()
        with pytest.raises(ValueError, match="not declared"):
            next_number(ctx, "ZZ", date(2026, 6, 30))
        assert conn.execute(select(m.number_series)).all() == before
        assert conn.execute(select(m.number_series).where(m.number_series.c.series == "ZZ")).all() == []


def test_a_planted_series_is_taken(base_books, monkeypatch):
    load_plugins()
    sp.register(monkeypatch, Plugin(
        manifest=sp.manifest("orchard", series=["ZZ"]),
        kind="business-module", title="Orchard", adds="Fruit trees.",
        artifact_digest="0" * 64))
    with base_books.begin() as conn:
        ctx = company_ctx(conn)
        assert next_number(ctx, "ZZ", date(2026, 6, 30)) == "ZZ-2026-00001"
        assert next_number(ctx, "ZZ", date(2026, 6, 30)) == "ZZ-2026-00002"
