"""Core 0042 parks a card for another person.

Empty books upgrade and downgrade: up, `approval` gains `parked` and the
one-pending index leaves out parked cards; down, a pending parked card
ends as expired first, then the index holds every pending card again
and the column drops.
"""
from __future__ import annotations

import pytest
from alembic import command
from sqlalchemy import inspect, text

from conftest import drop_everything, empty_books
from erpclaw_core.migrate import applied_revisions, config, upgrade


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


def _index_def(conn) -> str:
    return conn.execute(text("SELECT pg_get_indexdef(oid) FROM pg_class "
                             "WHERE relname = 'uq_approval_one_pending'")).scalar_one()


def _columns(conn) -> set[str]:
    return {c["name"] for c in inspect(conn).get_columns("approval")}


def _downgrade_core(eng, revision="core@0041"):
    with eng.begin() as conn:
        command.downgrade(config(conn), revision)


def test_empty_books_upgrade_and_downgrade(books):
    with books.begin() as conn:
        upgrade(conn, "0041")
        assert "0042" not in applied_revisions(conn)
        assert "parked" not in _columns(conn)
        assert "parked" not in _index_def(conn)
    with books.begin() as conn:
        upgrade(conn, "0042")
        assert "0042" in applied_revisions(conn)
        assert "parked" in _columns(conn)
        assert "NOT parked" in _index_def(conn)
    _downgrade_core(books)
    with books.connect() as conn:
        assert "0042" not in applied_revisions(conn)
        assert "parked" not in _columns(conn)
        assert "parked" not in _index_def(conn)
        assert "status" in _index_def(conn)
    with books.begin() as conn:
        upgrade(conn, "0042")
        assert "parked" in _columns(conn)
        assert "NOT parked" in _index_def(conn)
