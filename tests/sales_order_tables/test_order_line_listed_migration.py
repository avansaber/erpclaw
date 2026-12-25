"""The two revisions that give an order line and a quote line a mark for where the rate came from: books made before
them keep their lines with the mark empty, and a mark is only "yes", "no" or empty."""
from __future__ import annotations

import os
import sys
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backup"))
from backup_support import upgradeable_books  # noqa: E402

from erpclaw_core.migrate import applied_revisions, core_head, upgrade
from erpclaw_sales import tables as sales_t
from erpclaw_sales_quotes import tables as quote_t

from sales_order_tables_books import Books

pytestmark = pytest.mark.postgres_only("migration history")

D = Decimal


def _books_with_an_order_and_a_quote(engine) -> Books:
    b = Books(engine, "Mark Migration Co")
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    _, order = b.run("create_sales_order", customer="Acme Corporation", items=[{"item": "Copper Wire", "quantity": 6}])
    assert order.status == "committed", order.text
    _, quote = b.run("create_estimate", customer="Acme Corporation", items=[{"item": "Copper Wire", "quantity": 2}])
    assert quote.status == "committed", quote.text
    return b


def _as_before(engine, table: str, now: str, before: str) -> None:
    """The books as the revision found them: no column, and the branch one revision back."""
    with engine.begin() as conn:
        conn.execute(text(f'ALTER TABLE "{table}" DROP COLUMN listed'))
        conn.execute(text("UPDATE alembic_version SET version_num = :before WHERE version_num = :now"),
                     {"before": before, "now": now})


def test_old_order_lines_and_quote_lines_keep_their_mark_empty(engine):
    b = _books_with_an_order_and_a_quote(engine)
    upgradeable_books(engine, core_head(), "sales_0024")
    # the helper builds the order tables as far as sales_0024 (no mark yet) and the quote tables at their head
    _as_before(engine, "sales_estimate_line", "sq_0004", "sq_0003")
    with engine.begin() as conn:
        upgrade(conn, "sales@head")
        upgrade(conn, "sales_quotes@head")
    with engine.connect() as conn:
        applied = applied_revisions(conn)
        assert {"sales_0025", "sq_0004"} <= applied
        order_lines = conn.execute(select(sales_t.order_line.c.listed).where(
            sales_t.order_line.c.company_id == b.company)).scalars().all()
        quote_lines = conn.execute(select(quote_t.estimate_line.c.listed).where(
            quote_t.estimate_line.c.company_id == b.company)).scalars().all()
    assert order_lines == [None] and quote_lines == [None]


@pytest.mark.parametrize("table", ["sales_order_line", "sales_estimate_line"])
def test_a_mark_is_yes_no_or_empty(engine, table):
    b = _books_with_an_order_and_a_quote(engine)
    with engine.begin() as conn:  # the lines of a document are refused an update: only the check is tried here
        conn.execute(text(f'ALTER TABLE "{table}" DISABLE TRIGGER USER'))
    try:
        for value in ("yes", "no", None):
            with engine.begin() as conn:
                conn.execute(text(f'UPDATE "{table}" SET listed = :v WHERE company_id = :c'),
                             {"v": value, "c": b.company})
        with pytest.raises(DBAPIError):
            with engine.begin() as conn:
                conn.execute(text(f'UPDATE "{table}" SET listed = :v WHERE company_id = :c'),
                             {"v": "maybe", "c": b.company})
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'ALTER TABLE "{table}" ENABLE TRIGGER USER'))
