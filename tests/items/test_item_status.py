"""Item status, replacement and the buy/sell gate."""
import sys
from decimal import Decimal

import pytest
from sqlalchemy import select

sys.path.insert(0, "tests")

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core import masters
from erpclaw_core.items import item_allows
from erpclaw_core.plugins import REGISTRY


def propose(engine, name, fields):
    return approvals.propose(engine, REGISTRY.contracts[name], fields)


def approve(engine, card):
    return approvals.approve(engine, card.approval_id, card.digest)


def _add(engine, name, code=None, **extra):
    fields = {"name": name, "price": "10.00"}
    if code is not None:
        fields["code"] = code
    fields.update(extra)
    card = propose(engine, "add_item", fields)
    assert card.status == "card", (card.status, card.text)
    out = approve(engine, card)
    assert out.status == "committed", (out.status, out.text)


def _row(engine, name):
    with engine.connect() as conn:
        return dict(conn.execute(select(m.item).where(m.item.c.name == name)).mappings().one())


def test_discontinued_with_replacement_refuses_both_uses(engine):
    _add(engine, "P-200 Pump", code="P-200")
    _add(engine, "P-100 Pump", code="P-100")
    card = propose(engine, "change_item", {"item": "P-100 Pump", "replaced_by": "P-200 Pump"})
    assert card.status == "card"
    assert ["Status", "active → discontinued"] in card.card["lines"]
    assert ["Replaced by", "none → P-200 Pump"] in card.card["lines"]
    assert approve(engine, card).status == "committed"
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        row = _row(engine, "P-100 Pump")
        assert row["status"] == "discontinued"
        for use in ("buy", "sell"):
            with pytest.raises(Refusal) as exc:
                item_allows(ctx, row, use)
            assert exc.value.code == "item_blocked"
            assert exc.value.message == "P-100 is discontinued. It is replaced by P-200."
            assert exc.value.options == ["P-200"]
            assert exc.value.data["choices"] == [{"label": "P-200", "ref": "P-200 Pump"}]


def test_blocked_texts_name_code_or_name(engine):
    _add(engine, "Plain Widget")
    _add(engine, "Coded Widget", code="W-1")
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        plain = _row(engine, "Plain Widget")
        coded = _row(engine, "Coded Widget")
        plain = dict(plain, status="blocked_sale")
        coded = dict(coded, status="blocked_buy")
        with pytest.raises(Refusal) as exc:
            item_allows(ctx, plain, "sell")
        assert exc.value.message == "Plain Widget is blocked for sale."
        with pytest.raises(Refusal) as exc:
            item_allows(ctx, coded, "buy")
        assert exc.value.message == "W-1 is blocked for buying."
        assert item_allows(ctx, plain, "buy") is None
        assert item_allows(ctx, coded, "sell") is None
        both = dict(coded, status="blocked_all")
        for use in ("buy", "sell"):
            with pytest.raises(Refusal) as exc:
                item_allows(ctx, both, use)
            assert exc.value.message == "W-1 is blocked for buying and selling."
        disc = dict(plain, status="discontinued", replaced_by=None)
        with pytest.raises(Refusal) as exc:
            item_allows(ctx, disc, "buy")
        assert exc.value.message == "Plain Widget is discontinued."
        assert exc.value.options == []


def test_replacement_choice_carries_the_named_field(engine):
    _add(engine, "New Pump", code="P-200")
    _add(engine, "Old Pump", code="P-100")
    card = propose(engine, "change_item", {"item": "Old Pump", "replaced_by": "New Pump"})
    assert approve(engine, card).status == "committed"
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        row = _row(engine, "Old Pump")
        with pytest.raises(Refusal) as exc:
            item_allows(ctx, row, "sell", field="items.0.item")
        assert exc.value.data["field"] == "items.0.item"
        assert exc.value.data["choices"] == [{"label": "P-200", "ref": "New Pump"}]


def test_replace_cycle_for_self_and_chain(engine):
    _add(engine, "Pump A", code="A")
    with pytest.raises(Refusal) as exc:
        propose(engine, "change_item", {"item": "Pump A", "replaced_by": "Pump A"})
    assert exc.value.code == "replace_cycle"
    _add(engine, "Pump B", code="B")
    _add(engine, "Pump C", code="C")
    assert approve(engine, propose(engine, "change_item", {"item": "Pump A", "replaced_by": "Pump B"})).status == "committed"
    assert approve(engine, propose(engine, "change_item", {"item": "Pump B", "replaced_by": "Pump C"})).status == "committed"
    with pytest.raises(Refusal) as exc:
        propose(engine, "change_item", {"item": "Pump C", "replaced_by": "Pump A"})
    assert exc.value.code == "replace_cycle"
    assert exc.value.message == "A is already replaced by C."


def test_status_other_than_discontinued_clears_replacement(engine):
    _add(engine, "Next", code="N-2")
    _add(engine, "Prev", code="N-1")
    assert approve(engine, propose(engine, "change_item", {"item": "Prev", "replaced_by": "Next"})).status == "committed"
    assert _row(engine, "Prev")["replaced_by"] is not None
    card = propose(engine, "change_item", {"item": "Prev", "status": "active"})
    assert card.status == "card"
    assert approve(engine, card).status == "committed"
    row = _row(engine, "Prev")
    assert row["status"] == "active"
    assert row["replaced_by"] is None


def test_status_with_replacement_needs_discontinued(engine):
    _add(engine, "Spare", code="S-1")
    _add(engine, "Main", code="M-1")
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        propose(engine, "change_item", {"item": "Main", "status": "active", "replaced_by": "Spare"})


def test_change_with_replacement_through_the_door(engine):
    _add(engine, "Door New", code="DN-2")
    _add(engine, "Door Old", code="DN-1")
    person = door.person(engine)
    answered = door.act(engine, "change_item", {"item": "Door Old", "replaced_by": "Door New"}, person)
    assert answered["kind"] == "card"
    rows = [(r["label"], r["value"]) for r in answered["rows"]]
    assert ("Replaced by", "none → Door New") in rows
    done = door.approve(engine, answered["card_id"], answered["digest"], person)
    assert done["kind"] == "posted"
