"""The sales order card reads the free figure: with stock promised elsewhere it shows what is free
and how much is short, in the same words as before."""
from __future__ import annotations

from erpclaw_core import approvals
from erpclaw_core.plugins import REGISTRY

from issue_reservation_books import fresh, reserve


def _stock_lines(card):
    return [(label, value) for label, value in card.card["lines"] if label == "Stock"]


def test_the_order_card_shows_free_and_short(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    assert made.status == "committed", made.text
    card = approvals.propose(b.engine, REGISTRY.contracts["create_sales_order"],
                             {"customer": "Acme Corporation", "items": [{"item": "Widget", "quantity": "70"}],
                              "delivery_date": "2026-11-30"}, company_id=b.company)
    assert card.status == "card", (card.status, card.text)
    assert _stock_lines(card) == [("Stock", "60 available, 10 short")]


def test_the_order_card_shows_free_when_nothing_is_short(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    assert made.status == "committed", made.text
    card = approvals.propose(b.engine, REGISTRY.contracts["create_sales_order"],
                             {"customer": "Acme Corporation", "items": [{"item": "Widget", "quantity": "60"}],
                              "delivery_date": "2026-11-30"}, company_id=b.company)
    assert card.status == "card", (card.status, card.text)
    assert _stock_lines(card) == [("Stock", "60 available")]
