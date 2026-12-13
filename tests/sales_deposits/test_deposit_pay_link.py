"""A deposit invoice is an open invoice, so it takes a pay link for its open amount, as any invoice does.

On the demo books with payments switched on and a Stripe key in the store: the make_pay_link card for a deposit
shows the deposit's amount in the books currency. The preview calls no one.
"""
from __future__ import annotations

import sys
from pathlib import Path

from erpclaw_core import door

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "payments_links"))

from pay_links_support import owner, play, rows, stripe, switch_on_payments  # noqa: E402,F401


# 21. a 20% deposit on a quote of 500.00 asks 100.00 through its link
def test_a_deposit_takes_a_pay_link_for_its_amount(engine, stripe):
    switch_on_payments(engine)
    play(engine, "add_account", {"name": "Customer Deposits", "parent": "2000", "number": "2160"})
    _, quoted = play(engine, "create_estimate",
                     {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1", "rate": "500.00"}]})
    _, asked = play(engine, "request_deposit",
                    {"estimate": quoted["data"]["number"], "percent": 20, "account": "2160"})
    number = asked["data"]["number"]
    assert asked["data"]["total"] == "100.00", asked["data"]

    card = door.act(engine, "make_pay_link", {"invoice": number, "provider": "stripe"}, owner(engine))
    assert card["kind"] == "card", card
    assert stripe.requests == []  # the preview calls out to no one
    shown = rows(card)
    assert shown["Amount"] == "100.00 USD", shown
    assert shown["Invoice"] == f"{number} for Hooli, 100.00 USD open", shown
