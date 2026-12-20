"""The same-transaction check behind an order or quote moving back holds after the transaction id wraps.

The database lets an order go from completed back to delivered, and a converted quote back to open, only in
the transaction that cancels the invoice (and an order back a step in the transaction that writes a return
against it). It finds that transaction from the row's `xmin`, a 32-bit id with no epoch, so the check must
rebuild the 64-bit id in the epoch nearest the current transaction before it asks whether that id is still
in progress. A real wraparound cannot be set up in a test, so the rebuild itself is checked with crafted
inputs; the rules in force are checked for the old epoch-free cast; and the cancel card of a completed
order's invoice names the order going back, which a plain invoice's card does not.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select, text

from erpclaw_core import approvals
from erpclaw_core.plugins import REGISTRY
from erpclaw_sales import tables as sales_t

from sales_books import Books

HELPERS = ("erpclaw_sales_full_id", "erpclaw_estimate_full_id")
RULES = (("erpclaw_sales_order_update", "erpclaw_sales_full_id"),
         ("erpclaw_sales_estimate_update", "erpclaw_estimate_full_id"))

# (the row's 32-bit id, the current 64-bit id, the rebuilt 64-bit id). The current id is epoch 1 with low
# part 5 in the first three cases, and epoch 1 with low part 4294967290 in the last.
CASES = ((4294967290, 4294967301, 4294967290),
         (3, 4294967301, 4294967299),
         (7, 4294967301, 4294967303),
         (3, 8589934586, 8589934595))


@pytest.mark.postgres_only("database triggers")
def test_full_id_across_the_wrap(engine):
    """Each app's rebuild puts the 32-bit id in the epoch nearest the current id's."""
    with engine.connect() as conn:
        for name in HELPERS:
            assert conn.execute(text("SELECT to_regprocedure(:sig) IS NOT NULL"),
                                {"sig": f"{name}(bigint,xid8)"}).scalar(), name
        for xmin32, current, expected in CASES:
            for name in HELPERS:
                got = conn.execute(text(f"SELECT {name}(:xmin, cast(:cur AS xid8))::text::bigint"),
                                   {"xmin": xmin32, "cur": str(current)}).scalar_one()
                assert got == expected, (name, xmin32, current)


@pytest.mark.postgres_only("database triggers")
def test_rules_in_force_have_no_epoch_free_cast(engine):
    """Neither rule in force asks txid_status about the bare 32-bit cast; each asks pg_xact_status about
    the epoch-correct id from its own app's helper."""
    with engine.connect() as conn:
        for rule, helper in RULES:
            defn = conn.execute(text("SELECT pg_get_functiondef(oid) FROM pg_proc WHERE proname = :name"),
                                {"name": rule}).scalar_one()
            assert "txid_status(" not in defn, rule
            assert f"pg_xact_status({helper}(" in defn, rule


def _order_status(b: Books, number: str) -> str:
    with b.engine.connect() as conn:
        return conn.execute(select(sales_t.order.c.status).where(
            sales_t.order.c.company_id == b.company, sales_t.order.c.number == number)).scalar_one()


def _books(engine) -> Books:
    b = Books(engine, "Wrap Co")
    b.warehouse("Main Warehouse", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    b.receive("Copper Wire", "Main Warehouse", "20", "18.00", date(2026, 1, 1))
    return b


def _card_words(card) -> str:
    """Every string on the card, joined: the line is found wherever the card carries it."""
    if isinstance(card, str):
        return card
    if isinstance(card, dict):
        return " ".join(_card_words(v) for v in card.values())
    if isinstance(card, (list, tuple)):
        return " ".join(_card_words(v) for v in card)
    return ""


def _cancel_card(b: Books, invoice: str) -> str:
    out = approvals.propose(b.engine, REGISTRY.contracts["cancel_invoice"],
                            {"invoice": invoice}, company_id=b.company)
    assert out.status == "card", out.text
    return _card_words(out.card)


def test_cancel_card_names_the_order_going_back(engine):
    b = _books(engine)
    _, so = b.run("create_sales_order", customer="Acme Corporation",
                  items=[{"item": "Copper Wire", "quantity": 10}], delivery_date="2026-11-30")
    order = so.data["number"]
    _, d = b.run("deliver_order", order=order)
    assert d.status == "committed", d.text
    _, inv = b.run("create_invoice", customer="Acme Corporation", order=order)
    assert inv.status == "committed", inv.text
    assert _order_status(b, order) == "completed"

    words = _cancel_card(b, inv.data["number"])
    assert f"Order {order} goes back to delivered." in words, words

    _, plain = b.run("create_invoice", customer="Acme Corporation",
                     items=[{"item": "Copper Wire", "quantity": 1}])
    assert plain.status == "committed", plain.text
    assert "goes back to delivered" not in _cancel_card(b, plain.data["number"])
