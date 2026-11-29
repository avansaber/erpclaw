"""Sales read service for aged receivables: open invoices at a date."""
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
        return call_service(ctx, "reports", "sales.open_invoices", args)


def test_open_invoices_returns_number_customer_due_and_open_amount(fresh):
    _post(fresh, "add_customer", {"name": "Acme Corporation"})
    _post(fresh, "add_customer", {"name": "Wayne Enterprises"})
    _post(fresh, "add_item", {"name": "Service", "price": "100.00"})
    today = date.fromisoformat(door.books(fresh)["today"])
    inv1 = _post(
        fresh,
        "create_invoice",
        {"customer": "Acme Corporation", "items": [{"item": "Service", "quantity": "2"}]},
    )["data"]["number"]
    inv2 = _post(
        fresh,
        "create_invoice",
        {"customer": "Wayne Enterprises", "items": [{"item": "Service", "quantity": "1"}]},
    )["data"]["number"]
    _post(
        fresh,
        "record_payment",
        {"customer": "Acme Corporation", "amount": "50.00", "invoice": inv1},
    )

    out = _call(fresh, {"as_of": today.isoformat()})
    by = {r["invoice"]: r for r in out["invoices"]}
    assert set(by) == {inv1, inv2}
    from datetime import timedelta

    assert by[inv1]["customer"] == "Acme Corporation"
    assert by[inv1]["posting_date"] == today.isoformat()
    # due is 30 days after posting
    assert by[inv1]["due_date"] == (today + timedelta(days=30)).isoformat()
    assert by[inv1]["outstanding"] == "150.00"
    assert by[inv2]["outstanding"] == "100.00"

    # before posting: nothing open
    out = _call(fresh, {"as_of": (today - timedelta(days=1)).isoformat()})
    assert out["invoices"] == []

    # one customer only
    cid = _customer_id(fresh, "Wayne Enterprises")
    out = _call(fresh, {"as_of": today.isoformat(), "customer_id": cid})
    assert [r["invoice"] for r in out["invoices"]] == [inv2]

    # fully paid stays out
    _post(
        fresh,
        "record_payment",
        {"customer": "Wayne Enterprises", "amount": "100.00", "invoice": inv2},
    )
    out = _call(fresh, {"as_of": today.isoformat()})
    assert [r["invoice"] for r in out["invoices"]] == [inv1]
