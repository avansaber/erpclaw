"""File books of the last release, with an order line all billed that still holds 0.01 in received not billed, are
updated with no row changed; the next event on that line closes the 0.01.

The last release had no closing step: its receipt wrote the same rows as now, less the closing row and its posting.
The books are made here as that release made them: the events are played, then the closing row's table, its posting
and the purchases revision that made the table are taken away, and the chain head is set back to the posting
before. File books hold no trigger that refuses this; the PostgreSQL update is tested in
test_line_settlement_update.py.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import delete, inspect, select, text, update
from sqlalchemy.engine import make_url

from erpclaw_core import books_update, dialect, door
from erpclaw_core import models as m
from erpclaw_purchases import order_tables as ot
from tests.support.books import changed, picture
from tests.support.own_books import engine  # noqa: E402,F401  (updates run on a copy of file books)

SUPPLIER = "Copperline Metals"
ROD = "Brass Rod"
SETTLEMENT = "purchase_line_settlement"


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


def _as_the_last_release_wrote_them(books) -> None:
    """Take away what the last release never wrote: the closing table, its posting, and the purchases revision."""
    with books.begin() as conn:
        posting = conn.execute(select(m.posting).where(m.posting.c.voucher_type == SETTLEMENT)).mappings().one()
        last = conn.execute(select(m.posting.c.seq).where(m.posting.c.company_id == posting["company_id"])
                            .order_by(m.posting.c.seq.desc())).scalars().first()
        assert last == posting["seq"]  # the closing posting is the last one: the chain before it stays whole
        before = conn.execute(select(m.posting).where(m.posting.c.company_id == posting["company_id"],
                                                      m.posting.c.seq == posting["seq"] - 1)).mappings().one()
        conn.execute(delete(m.ledger_entry).where(m.ledger_entry.c.posting_id == posting["id"]))
        conn.execute(delete(m.posting).where(m.posting.c.id == posting["id"]))
        conn.execute(update(m.posting_chain_head).where(
            m.posting_chain_head.c.company_id == posting["company_id"]).values(
            last_seq=before["seq"], last_hash=before["hash"]))
        conn.execute(text(f"DROP TABLE {SETTLEMENT}"))
        # the last release had no tax left out on a receipt line: an old line holds nothing there
        conn.execute(text("UPDATE purchase_receipt_line SET tax_left_out = NULL"))
        conn.execute(text("UPDATE alembic_version SET version_num = 'purchases_0011' "
                          "WHERE version_num = 'purchases_0013'"))
        conn.execute(m.plugin_install.update().where(m.plugin_install.c.name == "purchases")
                     .values(artifact_digest="0" * 20))


def test_old_file_books_are_updated_and_an_old_cent_closes_at_the_next_event(engine, runtime_login, monkeypatch):
    if not dialect.is_sqlite(engine):
        pytest.skip("file books are made old by taking rows away; PostgreSQL refuses that by its triggers")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    books = engine
    _play(books, "add_supplier", name=SUPPLIER)
    _play(books, "add_item", name=ROD, price="3.3333", unit="each", kind="stock", valuation_method="fifo")
    _play(books, "set_match_tolerances", bill_needs_receipt=False)
    number = _play(books, "create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                   lines=[{"item": ROD, "quantity": "4", "rate": "3.3333"}])["data"]["number"]
    # Billed 1 + 1 + 1 first (9.99), then 3 received (10.00): all 3 in are billed, 0.01 stays open on the line.
    for _ in range(3):
        _play(books, "record_bill", supplier=SUPPLIER, lines=[{"item": ROD, "quantity": "1", "order": number}])
    _play(books, "receive_purchase_order", order=number, lines=[{"line": 1, "received": "3"}])
    _as_the_last_release_wrote_them(books)
    assert _balance(books, "Stock Received Not Billed") == Decimal("-0.01")
    old = picture(books)

    assert books_update.update(books, make_url(runtime_login).username)["updated"] is True

    with books.connect() as conn:
        assert SETTLEMENT in inspect(conn).get_table_names()
        assert conn.execute(select(ot.purchase_line_settlement)).all() == []
        assert conn.execute(select(ot.purchase_receipt_line.c.tax_left_out)).scalars().all() == [None]
    differ = changed(old, picture(books))
    # Only the update's own record changes: the purchases install row, and the audit rows it adds.
    assert set(differ) <= {"plugin_install", "audit_log"}, differ
    assert [len(differ["plugin_install"][k]) for k in ("added", "removed", "changed")] == [0, 0, 1], differ
    assert not differ.get("audit_log", {}).get("removed") and not differ.get("audit_log", {}).get("changed"), differ
    assert _balance(books, "Stock Received Not Billed") == Decimal("-0.01")

    # The next event on the line: the last unit comes in and is all rejected. Nothing more is in, and the line's
    # 0.01 is closed to price variance by this receipt.
    receipt = _play(books, "receive_purchase_order", order=number,
                    lines=[{"line": 1, "received": "1", "rejected": "1", "reason": "Bent"}])
    assert _balance(books, "Stock Received Not Billed") == 0
    with books.connect() as conn:
        row = conn.execute(select(ot.purchase_line_settlement)).mappings().one()
        posting = conn.execute(select(m.posting).where(m.posting.c.voucher_type == SETTLEMENT)).mappings().one()
        receipt_id = conn.execute(select(ot.purchase_receipt.c.id).where(
            ot.purchase_receipt.c.number == receipt["data"]["number"])).scalar_one()
    assert (row["source_type"], row["source_id"], str(row["amount"])) == ("purchase_receipt", receipt_id, "0.01")
    assert posting["voucher_id"] == row["id"]
