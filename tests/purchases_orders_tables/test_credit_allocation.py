"""A credit allocation names a payable item of its company in its currency."""
from __future__ import annotations

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from erpclaw_core import door
from erpclaw_core.common import new_id
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import tables as t

import purchases_orders_helpers as helpers


def _bill_with_payable(engine):
    """A bill recorded through the door, so its payable item is the core's own."""
    owner = door.person(engine)
    sup = helpers.supplier(engine)
    card = door.act(engine, "record_bill", {
        "supplier": sup["name"], "lines": [{"account": "Electricity", "amount": "250.00"}],
        "currency": helpers.CURRENCY}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    with engine.connect() as conn:
        bill = dict(conn.execute(select(t.purchase_bill).where(
            t.purchase_bill.c.supplier_id == sup["id"])).mappings().one())
        payable = dict(conn.execute(select(supplier_payable).where(
            supplier_payable.c.source_type == "supplier_bill",
            supplier_payable.c.source_id == bill["id"])).mappings().one())
    return sup, bill, payable


def _credit(engine, sup, bill) -> dict:
    credit = helpers.credit_row(bill["company_id"], bill["id"], sup["id"])
    with engine.begin() as conn:
        conn.execute(ot.supplier_credit.insert().values(**credit))
    return credit


def test_allocation_to_the_bill_payable_is_written(engine):
    sup, bill, payable = _bill_with_payable(engine)
    credit = _credit(engine, sup, bill)
    row = helpers.allocation_row(bill["company_id"], credit["id"], payable["id"])
    with engine.begin() as conn:
        conn.execute(ot.supplier_credit_allocation.insert().values(**row))
    with engine.connect() as conn:
        got = conn.execute(select(ot.supplier_credit_allocation.c.payable_id).where(
            ot.supplier_credit_allocation.c.id == row["id"])).scalar_one()
    assert got == payable["id"]


@pytest.mark.postgres_only("roles and grants")
def test_allocation_to_an_unknown_payable_is_refused(engine):
    sup, bill, _ = _bill_with_payable(engine)
    credit = _credit(engine, sup, bill)
    row = helpers.allocation_row(bill["company_id"], credit["id"], new_id())
    with pytest.raises(DBAPIError, match="the payable item is not the company's in this currency"):
        with engine.begin() as conn:
            conn.execute(ot.supplier_credit_allocation.insert().values(**row))


@pytest.mark.postgres_only("PostgreSQL catalogs")
def test_no_purchases_key_names_the_payables(engine):
    """A TRUNCATE of the payables meets their own refusal, never a key of these tables."""
    with engine.connect() as conn:
        found = conn.execute(text(
            "SELECT c.conname FROM pg_constraint c JOIN pg_class r ON r.oid = c.conrelid "
            "JOIN pg_class f ON f.oid = c.confrelid WHERE c.contype = 'f' "
            "AND f.relname = 'supplier_payable' AND r.relname = ANY(:names)"),
            {"names": [table.name for table in ot.TABLES]}).scalars().all()
    assert found == []
