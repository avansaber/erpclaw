"""Core 0041 widens the held-upload check to CSV and dates the payable hold.

Empty books and books with a held CSV upgrade and downgrade: up, the check
admits `text/csv`, `supplier_payable` gains `hold_until`, and the payable
row guard admits the hold and its release date; down, held CSV rows go
first, then the check narrows to three types, the column drops, and the
guard admits the hold alone.
"""
from __future__ import annotations

import pytest
from alembic import command
from sqlalchemy import inspect, select, text

from conftest import drop_everything, empty_books
from erpclaw_core import models as m
from erpclaw_core import uploads as core_uploads
from erpclaw_core.common import company_ctx
from erpclaw_core.migrate import applied_revisions, config, upgrade
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.plugins import Plugin

import service_plugins
from file_samples import PDF

CSV = b"name,amount\nacme,12.50\n"


@pytest.fixture
def books():
    """Empty books on the suite's PostgreSQL test database, emptied again afterwards."""
    eng = empty_books()
    try:
        yield eng
    finally:
        try:
            drop_everything(eng)
        finally:
            eng.dispose()


def _check_def(conn) -> str:
    return conn.execute(text("SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                             "WHERE conname = 'ck_upload_media_type'")).scalar_one()


def _payable_columns(conn) -> set[str]:
    return {c["name"] for c in inspect(conn).get_columns("supplier_payable")}


def _guard_def(conn) -> str:
    return conn.execute(text("SELECT pg_get_functiondef(oid) FROM pg_proc "
                             "WHERE proname = 'erpclaw_supplier_payable_update'")).scalar_one()


def _downgrade_core(eng, revision="core@0040"):
    with eng.begin() as conn:
        command.downgrade(config(conn), revision)


def test_empty_books_upgrade_and_downgrade(books):
    with books.begin() as conn:
        upgrade(conn, "0040")
        assert "0041" not in applied_revisions(conn)
        assert "'text/csv'" not in _check_def(conn)
        assert "hold_until" not in _payable_columns(conn)
        assert "'hold_until'" not in _guard_def(conn)
    with books.begin() as conn:
        upgrade(conn, "0041")
        assert "0041" in applied_revisions(conn)
        assert "'text/csv'" in _check_def(conn)
        assert "hold_until" in _payable_columns(conn)
        guard = _guard_def(conn)
        assert "'on_hold'" in guard and "'hold_until'" in guard
    _downgrade_core(books)
    with books.connect() as conn:
        assert "0041" not in applied_revisions(conn)
        assert "'text/csv'" not in _check_def(conn)
        assert "hold_until" not in _payable_columns(conn)
        guard = _guard_def(conn)
        assert "'on_hold'" in guard and "'hold_until'" not in guard
    with books.begin() as conn:
        upgrade(conn, "0041")
        assert "'text/csv'" in _check_def(conn)
        assert "hold_until" in _payable_columns(conn)
        guard = _guard_def(conn)
        assert "'on_hold'" in guard and "'hold_until'" in guard


def test_books_with_a_held_csv_downgrade_and_upgrade(engine, monkeypatch):
    plugin = Plugin(manifest=service_plugins.manifest("csv_reader", upload_types=["text/csv"]),
                    kind="business-module", artifact_digest="0" * 64)
    service_plugins.install(monkeypatch, engine, plugin)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        core_uploads.hold(ctx, "owner", "lines.csv", CSV)
        core_uploads.hold(ctx, "owner", "contract.pdf", PDF)
    with engine.connect() as conn:
        assert conn.execute(select(m.upload.c.name).where(
            m.upload.c.media_type == "text/csv")).scalars().all() == ["lines.csv"]
    _downgrade_core(engine)
    with engine.connect() as conn:
        assert conn.execute(select(m.upload.c.name)).scalars().all() == ["contract.pdf"]
        assert "'text/csv'" not in _check_def(conn)
        assert "hold_until" not in _payable_columns(conn)
        assert "0041" not in applied_revisions(conn)
    with engine.begin() as conn:
        upgrade(conn, "0041")
    with engine.connect() as conn:
        assert "'text/csv'" in _check_def(conn)
        assert "hold_until" in _payable_columns(conn)
        assert conn.execute(select(m.upload.c.name)).scalars().all() == ["contract.pdf"]
        assert {r[0] for r in conn.execute(select(supplier_payable.c.hold_until)).all()} <= {None}
