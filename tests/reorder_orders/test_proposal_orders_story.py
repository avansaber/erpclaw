"""A level, a sale under it, the list, the card, and the submitted order to the preferred supplier with
the suggested quantity; no order before the card is approved."""
from __future__ import annotations

from decimal import Decimal

from proposal_order_books import (approve, figures, fresh, order_count, orders, propose, proposals, rows,
                                  sell, set_level)

BOOK = "Nothing posts to the books: an order is a promise, not a debt."


def test_a_level_a_sale_the_card_and_the_order(engine):
    b = fresh(engine)
    set_level(b, item="Widget", warehouse="Main Warehouse", level="20", quantity="50",
              supplier="Elm Bearing Foundry")
    sell(b, "Widget", "85", "20.00")
    listed = proposals(b)
    assert listed.data == {"count": 1}
    assert "Widget @ Main Warehouse: 15 available of level 20, suggested 50." in listed.text

    card = propose(b)
    assert order_count(b) == 0
    assert rows(card) == [("Delivery date", "20 Nov 2026"), ("Supplier", "Elm Bearing Foundry"),
                          ("Warehouse", "Main Warehouse"), ("Widget", "50 x 20.00 = 1,000.00"),
                          ("Total", "1,000.00 USD")]
    assert figures(card) == [("Delivery date", []), ("Supplier", []), ("Warehouse", []),
                             ("Widget", ["20.00", "1000.00"]), ("Total", ["1000.00"])]
    assert card.card["books"] == [BOOK]
    assert order_count(b) == 0

    out = approve(b, card)
    assert out.status == "committed", (out.status, out.text)
    assert out.data == {"numbers": ["PO-2026-00001"], "count": 1}
    assert orders(b) == [{"number": "PO-2026-00001", "supplier": "Elm Bearing Foundry", "status": "submitted",
                          "total": Decimal("1000.00"),
                          "lines": [("Widget", Decimal("50"), Decimal("20.00"))]}]


def test_a_declined_card_makes_no_order(engine):
    from erpclaw_core import approvals

    b = fresh(engine)
    set_level(b, item="Widget", level="20", quantity="50", supplier="Elm Bearing Foundry")
    sell(b, "Widget", "85", "20.00")
    card = propose(b)
    approvals.decline(b.engine, card.approval_id)
    assert order_count(b) == 0


def test_a_second_approval_makes_no_second_order(engine):
    b = fresh(engine)
    set_level(b, item="Widget", level="20", quantity="50", supplier="Elm Bearing Foundry")
    sell(b, "Widget", "85", "20.00")
    card = propose(b)
    first = approve(b, card)
    again = approve(b, card)
    assert first.status == "committed", (first.status, first.text)
    assert again.data == first.data == {"numbers": ["PO-2026-00001"], "count": 1}
    assert order_count(b) == 1
