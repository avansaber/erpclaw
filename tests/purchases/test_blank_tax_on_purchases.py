"""A blank tax name on a bill line or a purchase order line is refused, never dropped, so that nothing is recorded
without the tax. Leaving the taxes out and an empty list still name none.

The demo books with a purchase tax INPUT10, a supplier, an item and a posting limit of 500.00.
"""
from __future__ import annotations

from contextlib import contextmanager

import pytest
from sqlalchemy import func, select

from erpclaw_core import approvals, door
from erpclaw_core import models as m
from erpclaw_purchases import bills as bills_module
from erpclaw_purchases import order_changes as changes_module
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import orders as orders_module
from erpclaw_purchases import tables as t

BLANK = "A tax name is blank. Name the tax, or leave it out."
ENDED = "Something changed since that card was made, so nothing was saved: "
BLANKS = [[""], ["   "], ["\t"], ["INPUT10", ""], [" ", "INPUT10"]]
IDS = ["empty", "spaces", "tab", "beside-a-name", "before-a-name"]
SUPPLIER = "Copperline Metals"
ITEM = "Survey Hour"
DELIVERY = "2026-11-20"


class Shop:
    def __init__(self, engine):
        self.engine = engine
        self.owner = door.person(engine)
        self.play("add_supplier", name=SUPPLIER)
        self.play("add_tax_rate", name="INPUT10", kind="purchase", rate="10")
        self.play("add_item", name=ITEM, price="30.00")

    def act(self, tool, **fields):
        return door.act(self.engine, tool, fields, self.owner)

    def card(self, tool, **fields):
        out = self.act(tool, **fields)
        assert out["kind"] == "card", out
        return out

    def approve(self, card):
        out = door.approve(self.engine, card["card_id"], card["digest"], self.owner)
        assert out["kind"] == "posted", out
        return out

    def play(self, tool, **fields):
        return self.approve(self.card(tool, **fields))

    def within(self, tool, **fields):
        out = self.act(tool, **fields)
        assert out["kind"] == "posted", out
        return out

    def limit(self):
        self.play("set_policy_limit", amount="500.00")

    def refused(self, field, tool, **fields):
        out = self.act(tool, **fields)
        assert (out["kind"], out.get("code"), out.get("field")) == ("refusal", "invalid_field", field), out
        assert out["text"] == BLANK

    def ended(self, card):
        out = door.approve(self.engine, card["card_id"], card["digest"], self.owner)
        assert (out["kind"], out.get("code")) == ("refusal", "invalid_field"), out
        assert out["text"] == ENDED + BLANK

    def counts(self) -> list[int]:
        with self.engine.connect() as conn:
            return [conn.scalar(select(func.count()).select_from(table))
                    for table in (t.purchase_bill, ot.purchase_order, m.posting)]


@pytest.fixture
def shop(engine):
    return Shop(engine)


@contextmanager
def older_build(monkeypatch, module=None):
    """Cards made inside are those of an older build: its app files differ, and the given module did not yet refuse
    a blank tax name."""
    with monkeypatch.context() as earlier:
        earlier.setattr(approvals, "impl_version", lambda contract: "older")
        if module:
            earlier.setattr(module, "refuse_blank_line_taxes", lambda *args: None)
        yield


def _bill_line(**more):
    return {"account": "Electricity", "amount": "100.00", **more}


def _order_line(**more):
    return {"item": ITEM, "quantity": "2", "account": "Electricity", **more}


def _bill(*lines, **more):
    return {"supplier": SUPPLIER, "date": "2026-10-16", "lines": list(lines), **more}


def _order(*lines):
    return {"supplier": SUPPLIER, "delivery_date": DELIVERY, "lines": list(lines)}


# ---------------------------------------------------------------- bills

@pytest.mark.parametrize("names", BLANKS, ids=IDS)
def test_a_blank_tax_name_on_a_bill_line_is_refused(shop, names):
    shop.limit()
    before = shop.counts()

    shop.refused("lines.1.taxes", "record_bill", **_bill(_bill_line(), _bill_line(taxes=names)))
    assert shop.counts() == before


def test_a_blank_tax_name_on_a_draft_bill_is_refused(shop):
    shop.limit()
    before = shop.counts()

    shop.refused("lines.0.taxes", "record_bill", **_bill(_bill_line(taxes=[""]), submit=False))
    assert shop.counts() == before


@pytest.mark.parametrize("more", [{}, {"taxes": []}], ids=["left-out", "empty-list"])
def test_a_bill_line_that_names_no_tax_still_takes_none(shop, more):
    shop.limit()

    assert shop.within("record_bill", **_bill(_bill_line(**more)))["data"]["total"] == "100.00"


# ---------------------------------------------------------------- purchase orders

@pytest.mark.parametrize("names", BLANKS, ids=IDS)
def test_a_blank_tax_name_on_a_purchase_order_line_is_refused(shop, names):
    shop.limit()
    before = shop.counts()

    shop.refused("lines.1.taxes", "create_purchase_order", **_order(_order_line(), _order_line(taxes=names)))
    assert shop.counts() == before


@pytest.mark.parametrize("more", [{}, {"taxes": None}, {"taxes": []}], ids=["left-out", "null", "empty-list"])
def test_a_purchase_order_line_that_names_no_tax_still_takes_none(shop, more):
    shop.limit()

    shop.within("create_purchase_order", **_order(_order_line(**more)))
    with shop.engine.connect() as conn:
        assert [str(v) for v in conn.scalars(select(ot.purchase_order.c.total))] == ["60.00"]


def test_a_blank_tax_name_on_a_line_added_to_a_purchase_order_is_refused(shop):
    number = shop.play("create_purchase_order", **_order(_order_line()))["data"]["number"]
    shop.limit()

    shop.refused("add_lines.0.taxes", "change_purchase_order", order=number, add_lines=[_order_line(taxes=[""])])
    with shop.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(ot.purchase_order_line)) == 1
        assert conn.scalar(select(ot.purchase_order.c.revision)) == 1


# ---------------------------------------------------------------- what already waits or is stored

def test_a_waiting_bill_card_with_a_blank_tax_name_ends_with_the_refusal(shop, monkeypatch):
    with older_build(monkeypatch, bills_module):
        card = shop.card("record_bill", **_bill(_bill_line(taxes=[""])))
    before = shop.counts()

    shop.ended(card)
    assert shop.counts() == before
    assert shop.play("record_bill", **_bill(_bill_line(taxes=["INPUT10"])))["data"]["total"] == "110.00"


def test_a_waiting_purchase_order_card_with_a_blank_tax_name_ends_with_the_refusal(shop, monkeypatch):
    with older_build(monkeypatch, orders_module):
        card = shop.card("create_purchase_order", **_order(_order_line(taxes=[""])))
    before = shop.counts()

    shop.ended(card)
    assert shop.counts() == before
    shop.play("create_purchase_order", **_order(_order_line(taxes=["INPUT10"])))
    with shop.engine.connect() as conn:
        assert [str(v) for v in conn.scalars(select(ot.purchase_order.c.total))] == ["66.00"]


def test_a_waiting_added_order_line_with_a_blank_tax_name_ends_with_the_refusal(shop, monkeypatch):
    number = shop.play("create_purchase_order", **_order(_order_line()))["data"]["number"]
    with older_build(monkeypatch, changes_module):
        card = shop.card("change_purchase_order", order=number, add_lines=[_order_line(taxes=[""])])
    stored = select(ot.purchase_order.c.total, ot.purchase_order.c.revision)

    shop.ended(card)
    with shop.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(ot.purchase_order_line)) == 1
        assert [(str(total), revision) for total, revision in conn.execute(stored)] == [("60.00", 1)]
    shop.play("change_purchase_order", order=number, add_lines=[_order_line(taxes=["INPUT10"])])
    with shop.engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(ot.purchase_order_line)) == 2


def test_a_waiting_card_of_an_older_build_with_right_tax_names_is_remade_and_posts(shop, monkeypatch):
    with older_build(monkeypatch):
        card = shop.card("record_bill", **_bill(_bill_line(taxes=["INPUT10"])))
    before = shop.counts()

    fresh = door.approve(shop.engine, card["card_id"], card["digest"], shop.owner)
    assert fresh["kind"] == "card" and fresh["card_id"] != card["card_id"], fresh
    assert shop.counts() == before
    assert shop.approve(fresh)["data"]["total"] == "110.00"


def test_a_draft_bill_stored_by_an_older_build_from_a_blank_tax_name_still_submits(shop, monkeypatch):
    with older_build(monkeypatch, bills_module):
        draft = shop.play("record_bill", **_bill(_bill_line(taxes=["INPUT10", ""]), submit=False))["data"]["number"]

    assert shop.play("submit_bill", bill=draft)["data"]["number"] == draft
