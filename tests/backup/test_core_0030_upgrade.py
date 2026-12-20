"""Books that hold supplier rows upgrade through core 0030.

0030 backfills the new functional columns. `supplier_payable` and
`supplier_payment` admit only their named columns to change, a reversed
payment never changes again, and `supplier_payment_allocation` refuses
every UPDATE (0015), so the backfill must set those guards aside for its
one statements and leave them standing afterwards.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from backup_support import assert_currency_rows_upgraded, snapshot, upgradeable_books
from erpclaw_core import door
from erpclaw_core.migrate import applied_revisions, core_head, upgrade


def _bill_pay_and_reverse(engine, owner) -> None:
    """A home bill, a part payment of it, a second bill paid in full with the
    first bill's remainder, and the reversal of that second payment, through
    the door."""
    card = door.act(engine, "add_supplier", {"name": "Berlin Supplier"}, owner)
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    first = door.act(engine, "record_bill", {
        "supplier": "Berlin Supplier", "lines": [{"account": "Electricity", "amount": "800.00"}],
        "date": "2026-10-20"}, owner)
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    part = door.act(engine, "pay_supplier", {"supplier": "Berlin Supplier", "amount": "300.00"}, owner)
    assert door.approve(engine, part["card_id"], part["digest"], owner)["kind"] == "posted"
    second = door.act(engine, "record_bill", {
        "supplier": "Berlin Supplier", "lines": [{"account": "Electricity", "amount": "250.00"}],
        "date": "2026-10-21"}, owner)
    assert door.approve(engine, second["card_id"], second["digest"], owner)["kind"] == "posted"
    full = door.act(engine, "pay_supplier", {"supplier": "Berlin Supplier", "amount": "750.00"}, owner)
    assert full["kind"] == "card", full
    paid = door.approve(engine, full["card_id"], full["digest"], owner)
    assert paid["kind"] == "posted", paid
    rev = door.act(engine, "reverse_supplier_payment", {"payment": paid["data"]["number"]}, owner)
    assert rev["kind"] == "card", rev
    assert door.approve(engine, rev["card_id"], rev["digest"], owner)["kind"] == "posted"


def test_books_with_supplier_rows_upgrade_through_core_0030(engine):
    _bill_pay_and_reverse(engine, door.person(engine))
    # Core only crosses 0030 below; sales stays at sales_0007 so only the core
    # backfill runs here (sales_0008 has its own test).
    upgradeable_books(engine, "0029", "sales_0007")
    before = snapshot(engine)
    for table in ("supplier_payable", "supplier_payment", "supplier_payment_allocation"):
        assert before[table], table
    assert {row["status"] for row in before["supplier_payment"]} == {"posted", "reversed"}
    with engine.begin() as conn:
        upgrade(conn)
    with engine.connect() as conn:
        assert core_head() in applied_revisions(conn)
    after = snapshot(engine)
    for name, rows in before.items():
        if name in ("alembic_version", "plugin_install"):
            continue
        if name == "currency":
            # On the way to head the currency rows become ISO 4217's: every old code keeps its places.
            assert_currency_rows_upgraded(after[name], rows)
            continue
        assert len(after[name]) == len(rows), name
        # Every original column, including every amount, kept byte for byte.
        assert [{k: row[k] for k in old} for old, row in zip(rows, after[name])] == rows, name
    # The backfill: old rows are home-only, so the rate stays null and the
    # functional columns equal the stored currency and amounts.
    for row in after["supplier_payable"]:
        assert (row["rate"], row["functional_currency"], row["functional_amount"],
                row["functional_outstanding"]) == (
            None, row["currency"], row["amount"], row["outstanding"])
    for row in after["supplier_payment"]:
        assert (row["rate"], row["functional_currency"], row["functional_amount"],
                row["functional_outstanding"]) == (
            None, row["currency"], row["amount"], row["unallocated"])
    for row in after["supplier_payment_allocation"]:
        assert row["functional_amount"] == row["amount"]
    # The guards stand: no other UPDATE of the three tables passes (each probe
    # its own transaction, since a refused UPDATE aborts its own).
    with engine.begin() as conn:
        with pytest.raises(DBAPIError, match="only .* may change"):
            conn.execute(text("UPDATE supplier_payable SET amount = '999.00'"))
    with engine.begin() as conn:
        with pytest.raises(DBAPIError, match="only .* may change"):
            conn.execute(text("UPDATE supplier_payment SET amount = '999.00' WHERE status = 'posted'"))
    with engine.begin() as conn:
        with pytest.raises(DBAPIError, match="supplier_payment_allocation: UPDATE refused"):
            conn.execute(text("UPDATE supplier_payment_allocation SET functional_amount = functional_amount"))
    with engine.begin() as conn:
        with pytest.raises(DBAPIError, match="UPDATE refused"):
            conn.execute(text("UPDATE supplier_payment SET status = status WHERE status = 'reversed'"))
