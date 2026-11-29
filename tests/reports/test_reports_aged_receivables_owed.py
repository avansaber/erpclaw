"""The aged receivables total is recorded as owed, not total."""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.masters import create_item, create_party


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


def _ensure_customer(engine, name):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        pid = ctx.conn.execute(
            select(m.party.c.id).where(
                m.party.c.company_id == ctx.company_id,
                m.party.c.kind == "customer",
                m.party.c.name == name,
            )
        ).scalar_one_or_none()
        if pid is None:
            pid = create_party(ctx, "customer", name)
        return pid


def _ensure_item(engine, name, price):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        iid = ctx.conn.execute(
            select(m.item.c.id).where(
                m.item.c.company_id == ctx.company_id, m.item.c.name == name
            )
        ).scalar_one_or_none()
        if iid is None:
            iid = create_item(ctx, name, Decimal(price))
        return iid


def _post_card(engine, action, fields, owner):
    card = door.act(engine, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def test_total_recorded_as_owed(fresh):
    _ensure_customer(fresh, "Acme Corporation")
    _ensure_item(fresh, "Test Service", "100.00")
    owner = _owner(fresh)
    posted = _post_card(
        fresh,
        "create_invoice",
        {"customer": "Acme Corporation", "items": [{"item": "Test Service", "quantity": "1"}]},
        owner,
    )
    assert posted["data"]["number"]
    res = door.act(fresh, "get_report", {"report": "aged_receivables"}, owner)
    assert res["kind"] == "read"
    assert res["data"]["total"] == "100.00"
    assert [(a["what"], a["of"], a["value"]) for a in res["amounts"]][0] == (
        "total",
        "owed",
        "100.00",
    )
