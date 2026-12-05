"""A supplier credit lowering what is owed, and the wait rule it shares with the supplier.

The credit lowers the item's outstanding, pays it at zero, refuses above the outstanding, and refuses outside an
approved card; the payment skip leaves waiting items out of the open list as of a day.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core import payables
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.money import to_decimal
from erpclaw_core.plugins import REGISTRY

from credit_plant import planted_credit
from hold_helpers import SUPPLIER, bill, bill_item, dated, run, supplier

DAY = date(2026, 11, 15)


def audit_rows(engine, action):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return [dict(r) for r in conn.execute(select(m.audit_log).where(
            m.audit_log.c.company_id == ctx.company_id, m.audit_log.c.action == action)).mappings()]


def test_a_credit_lowers_the_item_and_pays_it_at_zero(engine, dated, planted_credit):
    supplier(engine)
    number = bill(engine, "300.00")
    out = run(engine, "plant_supplier_credit", {"bill": number, "amount": "60.00", "post": False})
    assert out.status == "committed", (out.status, out.text)
    item = bill_item(engine, number)
    assert to_decimal(item["outstanding"]) == to_decimal("240.00")
    assert to_decimal(item["functional_outstanding"]) == to_decimal("240.00")
    assert item["status"] == "open"
    rows = audit_rows(engine, "apply_credit")
    assert len(rows) == 1 and rows[0]["document_id"] == item["id"]
    out = run(engine, "plant_supplier_credit", {"bill": number, "amount": "240.00", "post": False})
    assert out.status == "committed", (out.status, out.text)
    item = bill_item(engine, number)
    assert to_decimal(item["outstanding"]) == to_decimal("0.00")
    assert item["status"] == "paid"


def test_a_credit_above_the_outstanding_is_refused_and_writes_nothing(engine, dated, planted_credit):
    supplier(engine)
    number = bill(engine, "300.00")
    owner = door.person(engine)
    card = door.act(engine, "plant_supplier_credit",
                    {"bill": number, "amount": "400.00", "post": False}, owner)
    assert card["kind"] == "card", card
    out = door.approve(engine, card["card_id"], card["digest"], owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "credit_above_outstanding", out
    assert number in out["text"] and "300.00" in out["text"]
    item = bill_item(engine, number)
    assert to_decimal(item["outstanding"]) == to_decimal("300.00")
    assert item["status"] == "open"
    assert audit_rows(engine, "apply_credit") == []


def test_a_credit_and_a_hold_outside_an_approved_card_are_refused(engine, dated):
    supplier(engine)
    number = bill(engine, "300.00")
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        item = bill_item(engine, number)
        with pytest.raises(Refusal) as found:
            payables.apply_credit(ctx, item_id=item["id"], amount="60.00",
                                  source_type="supplier_credit", source_id="planted")
        assert found.value.code == "not_approved"
        with pytest.raises(Refusal) as found:
            payables.set_hold(ctx, source_type="supplier_bill", source_id=item["source_id"],
                              on=True, until=None)
        assert found.value.code == "not_approved"


def test_the_wait_ends_on_its_release_date():
    assert payables.is_held({"on_hold": True, "hold_until": None}, DAY) is True
    assert payables.is_held({"on_hold": True, "hold_until": date(2026, 11, 16)}, DAY) is True
    assert payables.is_held({"on_hold": True, "hold_until": DAY}, DAY) is False
    assert payables.is_held({"on_hold": True, "hold_until": date(2026, 11, 14)}, DAY) is False
    assert payables.is_held({"on_hold": False, "hold_until": None}, DAY) is False
    assert payables.is_held({}, DAY) is False


def test_the_open_list_leaves_waiting_items_out_as_of_a_day(engine, dated):
    supplier(engine)
    first = bill(engine, "180.00")
    second = bill(engine, "120.00")
    run(engine, "hold_bill", {"bill": first, "release_date": "2026-11-16"})
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        supplier_id = conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == ctx.company_id, m.party.c.name == SUPPLIER)).scalar_one()
        assert [r["number"] for r in payables.open_items(ctx, supplier_id)] == [first, second]
        assert [r["number"] for r in payables.open_items(ctx, supplier_id, exclude_held=True)] == [second]
        assert [r["number"] for r in payables.open_items(ctx, supplier_id, exclude_held=date(2026, 11, 16))] == [
            first, second]
        assert [r["number"] for r in payables.open_items(ctx, supplier_id, date(2026, 11, 12),
                                                         exclude_held=True)] == []
    with pytest.raises(TypeError):
        with engine.connect() as conn:
            payables.open_items(company_ctx(conn), supplier_id, exclude_held="tomorrow")
