"""Books of the last release get the table of closing rows by the update, with no row changed; the next event that
brings an order line to all billed closes it, and a posted closing row can't be deleted.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from erpclaw_core import books_update, door
from erpclaw_core import models as m
from erpclaw_purchases import order_tables as ot
from tests.support.own_books import engine  # noqa: E402,F401  (updates run on a copy of file books)

SUPPLIER = "Copperline Metals"
ROD = "Brass Rod"


def _play(engine, action, **fields) -> dict:
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _balance(engine, account):
    with engine.connect() as conn:
        rows = conn.execute(select(m.ledger_entry.c.debit, m.ledger_entry.c.credit).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(m.account.c.name == account)).all()
    return sum((Decimal(str(d)) - Decimal(str(c)) for d, c in rows), Decimal(0))


def _counts(engine) -> dict:
    with engine.connect() as conn:
        return {table: conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                for table in ("posting", "ledger_entry", "purchase_receipt_line", "purchase_bill_line")}


@pytest.mark.postgres_only("migration history")
def test_old_books_get_the_closing_table_and_the_next_event_closes(engine, runtime_login, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    books = engine
    _play(books, "add_supplier", name=SUPPLIER)
    _play(books, "add_item", name=ROD, price="3.3333", unit="each", kind="stock", valuation_method="fifo")
    _play(books, "set_match_tolerances", bill_needs_receipt=False)
    number = _play(books, "create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                   lines=[{"item": ROD, "quantity": "4", "rate": "3.3333"}])["data"]["number"]
    for _ in range(3):
        _play(books, "record_bill", supplier=SUPPLIER, lines=[{"item": ROD, "quantity": "1", "order": number}])
    with books.begin() as conn:
        conn.execute(text("DROP TABLE purchase_line_settlement"))
        conn.execute(text("ALTER TABLE purchase_receipt_line DROP COLUMN tax_left_out"))
        conn.execute(text("UPDATE alembic_version SET version_num = 'purchases_0011' "
                          "WHERE version_num = 'purchases_0013'"))
        conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "purchases")
                     .values(artifact_digest="0" * 20))
    before = _counts(books)

    assert books_update.update(books, make_url(runtime_login).username)["updated"] is True

    with books.connect() as conn:
        assert "purchase_line_settlement" in inspect(conn).get_table_names()
        assert "tax_left_out" in {c["name"] for c in inspect(conn).get_columns("purchase_receipt_line")}
        assert conn.execute(select(ot.purchase_line_settlement)).all() == []
    assert _counts(books) == before
    _play(books, "receive_purchase_order", order=number, lines=[{"line": 1, "received": "3"}])
    assert _balance(books, "Stock Received Not Billed") == 0
    with books.connect() as conn:
        row = conn.execute(select(ot.purchase_line_settlement)).mappings().one()
    assert (row["source_type"], str(row["amount"])) == ("purchase_receipt", "0.01")
    with pytest.raises(DBAPIError):
        with books.begin() as conn:
            conn.execute(text("DELETE FROM purchase_line_settlement"))
