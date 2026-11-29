"""Sales read service for income by customer: income per customer in a period."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import call_service


@pytest.fixture
def fresh():
    from conftest import drop_everything, empty_books
    from erpclaw_core.db import mark_demo
    from erpclaw_core.setup import create_company

    eng = empty_books()
    create_company(eng, "Test Co")
    mark_demo(eng)
    yield eng
    drop_everything(eng)
    eng.dispose()


def _owner(engine):
    return door.person(engine)


def _post(engine, action, fields):
    owner = _owner(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(engine, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def _customer_id(engine, name):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return ctx.conn.execute(
            select(m.party.c.id).where(
                m.party.c.company_id == ctx.company_id,
                m.party.c.kind == "customer",
                m.party.c.name == name,
            )
        ).scalar_one()


def _call(engine, args):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return call_service(ctx, "reports", "sales.income_by_customer", args)


def test_income_by_customer_nets_credits_and_honours_status(fresh):
    _post(fresh, "add_customer", {"name": "Bright Dental"})
    _post(fresh, "add_customer", {"name": "Berlin Dental"})
    _post(fresh, "add_item", {"name": "Filling", "price": "270.00"})
    _post(fresh, "add_item", {"name": "Polish", "price": "10.00"})
    _post(fresh, "add_item", {"name": "Crown", "price": "800.00"})
    _post(
        fresh,
        "create_invoice",
        {"customer": "Bright Dental", "items": [{"item": "Filling", "quantity": "1"}]},
    )
    small = _post(
        fresh,
        "create_invoice",
        {"customer": "Bright Dental", "items": [{"item": "Polish", "quantity": "10"}]},
    )["data"]["number"]
    _post(
        fresh,
        "create_invoice",
        {"customer": "Berlin Dental", "items": [{"item": "Crown", "quantity": "1"}]},
    )
    _post(fresh, "create_credit_note", {"invoice": small, "items": [{"item": "Polish", "quantity": "2"}]})

    today = date.fromisoformat(door.books(fresh)["today"])
    out = _call(fresh, {"start": "2026-01-01", "end": "2026-12-31"})
    by = {r["customer"]: r for r in out["rows"]}
    assert set(by) == {"Bright Dental", "Berlin Dental"}
    assert (by["Berlin Dental"]["invoiced"], by["Berlin Dental"]["credit_notes"]) == ("800.00", "0")
    assert (by["Bright Dental"]["invoiced"], by["Bright Dental"]["credit_notes"]) == ("370.00", "20.00")

    # one customer only
    cid = _customer_id(fresh, "Berlin Dental")
    out = _call(fresh, {"start": "2026-01-01", "end": "2026-12-31", "customer_id": cid})
    assert [(r["customer"], r["invoiced"]) for r in out["rows"]] == [("Berlin Dental", "800.00")]

    # empty period
    out = _call(fresh, {"start": "2025-01-01", "end": "2025-12-31"})
    assert out["rows"] == []

    # a fully credited invoice stays out of invoiced
    _post(fresh, "add_customer", {"name": "Solo Dental"})
    _post(fresh, "add_item", {"name": "Implant", "price": "100.00"})
    number = _post(
        fresh,
        "create_invoice",
        {"customer": "Solo Dental", "items": [{"item": "Implant", "quantity": "1"}]},
    )["data"]["number"]
    _post(fresh, "create_credit_note", {"invoice": number, "everything": True})
    solo = _customer_id(fresh, "Solo Dental")
    out = _call(fresh, {"start": "2026-01-01", "end": "2026-12-31", "customer_id": solo})
    assert [(r["invoiced"], r["credit_notes"]) for r in out["rows"]] == [("0", "100.00")]
    assert today.isoformat()  # pinned today exists
