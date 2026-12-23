"""Books of the last release, holding open orders and a repeating invoice, are updated and used to the end.

The books of the last release are made here as that release made them: an order's lines without their taxes and a
schedule's taxes held by name. Their new columns are taken away and the books are updated by the owner's command.
"""
from __future__ import annotations

from decimal import Decimal
import json

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import make_url

from erpclaw_core import books_update, door
from erpclaw_core import models as m
from erpclaw_purchases import receipt_value
from erpclaw_sales.recurring import recurring_line
from tests.support.own_books import engine  # noqa: E402,F401  (updates run on a copy of file books)

SUPPLIER = "Copperline Metals"
ROD, WIRE = "Brass Rod", "Copper Wire"


def _play(engine, action, **fields) -> dict:
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card


def _balance(engine, account):
    with engine.connect() as conn:
        rows = conn.execute(select(m.ledger_entry.c.debit, m.ledger_entry.c.credit).join(
            m.account, m.account.c.id == m.ledger_entry.c.account_id).where(m.account.c.name == account)).all()
    return sum(debit for debit, _ in rows) - sum(credit for _, credit in rows)


def _order(engine) -> str:
    owner = door.person(engine)
    card = door.act(engine, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": ROD, "quantity": "10", "rate": "11.00", "taxes": ["INCL10"]}]}, owner)
    return door.approve(engine, card["card_id"], card["digest"], owner)["data"]["number"]


def _bill(engine, number, quantity, **more):
    _play(engine, "record_bill", supplier=SUPPLIER,
          lines=[{"item": ROD, "quantity": quantity, "order": number, **more}])


def _receive(engine, number, quantity):
    _play(engine, "receive_purchase_order", order=number, lines=[{"line": 1, "received": quantity}])


@pytest.mark.postgres_only("migration history")
def test_books_of_the_last_release_are_updated_then_received_and_billed_to_the_end(engine, runtime_login,
                                                                                   monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    books = engine
    _play(books, "add_supplier", name=SUPPLIER)
    _play(books, "add_tax_rate", name="INCL10", kind="purchase", rate="10", price_included=True)
    _play(books, "add_tax_rate", name="VAT10", kind="sale", rate="10")
    _play(books, "add_item", name=ROD, price="11.00", unit="each", kind="stock", valuation_method="fifo")
    _play(books, "set_match_tolerances", bill_needs_receipt=False)
    part_received, billed_ahead = _order(books), _order(books)
    with monkeypatch.context() as last_release:  # the last release received goods at the full price
        last_release.setattr(receipt_value, "terms", lambda ctx, line: receipt_value.Terms(None))
        _receive(books, part_received, "4")
    _bill(books, billed_ahead, "5", taxes=[])
    _play(books, "create_recurring_invoice", customer="Hooli", unit="month", start_date="2026-12-01",
          items=[{"item": WIRE, "quantity": "1", "rate": "100.00", "taxes": ["VAT10"]}])
    with books.begin() as conn:
        conn.execute(recurring_line.update().values(taxes=json.dumps(["vat10"])))
        conn.execute(text("ALTER TABLE purchase_order_line DROP COLUMN taxes, DROP COLUMN untaxed"))
        conn.execute(text("DROP TABLE purchase_line_settlement"))
        conn.execute(text("ALTER TABLE purchase_receipt_line DROP COLUMN tax_left_out"))
        conn.execute(text("UPDATE alembic_version SET version_num = 'purchases_0010' "
                          "WHERE version_num = 'purchases_0013'"))
        conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "purchases")
                     .values(artifact_digest="0" * 20))

    assert books_update.update(books, make_url(runtime_login).username)["updated"] is True

    with books.connect() as conn:
        assert "taxes" in {column["name"] for column in inspect(conn).get_columns("purchase_order_line")}
    # Both orders are received and billed to the end. The old receipt holds the included tax, so its bill does not
    # fill it in; the goods received after the update come in without it, so their bills claim it. The 5 billed
    # ahead without the tax leave that tax (5.00) in price variance as a cost.
    _receive(books, part_received, "6")
    _bill(books, part_received, "4", receipt="PRN-2026-00001")
    _bill(books, part_received, "6", receipt="PRN-2026-00002")
    _receive(books, billed_ahead, "10")
    card = _play(books, "record_bill", supplier=SUPPLIER,
                 lines=[{"item": ROD, "quantity": "5", "order": billed_ahead}])
    assert "so this bill claims 5.00" in json.dumps(card), card
    assert _balance(books, "Stock Received Not Billed") == 0
    assert _balance(books, "Purchase Price Variance") == Decimal("5.00")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-01")
    made = _play(books, "make_due_invoices", date="2026-12-01")
    assert "110.00" in json.dumps(made), made
