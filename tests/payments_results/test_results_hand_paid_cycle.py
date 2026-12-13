"""The money cycle of a card payment recorded by hand, its payout, and its refund recorded by hand.

The owner records Hooli's card payment of 135.00 by hand into the bank, 1100. The provider pays out the
135.00 it took, and the payout posts from the staged results to the bank (Dr 1100, Cr 1195 clearing). The
provider then refunds the 135.00, and `record_hand_paid_refund` takes it off the hand payment, out of 1100,
the account that payment went into. No later payout posts. The bank holds the one payout that arrived, and
clearing equals the provider's balance after the refund, so the clearing difference is nothing. Had the refund
come out of clearing, the bank would hold 270.00 and clearing -270.00.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from erpclaw_core import door, ledger
from erpclaw_core.common import company_ctx

from erpclaw_payments import hand_refunds as _tool

from results_support import (ARRIVED, DAY, add_customer, add_item, finding_row, ledger_lines, make_invoice,
                             plant_finding, plant_link, play, post_results, set_up_provider, stage)  # noqa: F401


def _balance(engine, number: str) -> Decimal:
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return ledger.balance(ctx, ledger.account_by_number(ctx, number)["id"], date.fromisoformat(DAY))


def test_a_hand_paid_card_payment_its_payout_and_its_refund_leave_clearing_at_the_provider_balance(
        stage, monkeypatch):
    engine, owner = stage
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    set_up_provider(engine, "stripe")
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    plant_link(engine, "stripe", number, "Hooli", "135.00")
    play(engine, owner, "record_payment",
         {"invoice": number, "amount": "135.00", "method": "card", "account": "1100"}, DAY, monkeypatch)
    payout_id = plant_finding(engine, "stripe", "payout", "po_402", "135.00", arrival=ARRIVED)
    _, paid_out = post_results(engine, owner)
    assert sorted(ledger_lines(paid_out)) == [("1100", "debit", "135.00", None),
                                              ("1195", "credit", "135.00", None)]
    assert finding_row(engine, payout_id)["state"] == "posted"
    plant_finding(engine, "stripe", "refund", "re_402", "135.00", charge="ch_402", invoice=number)
    card = door.act(engine, _tool.NAME, {"invoice": number}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert sorted(ledger_lines(posted)) == [("1100", "credit", "135.00", None),
                                            ("1200", "debit", "135.00", "Hooli")]
    provider_balance = Decimal("135.00") - Decimal("135.00") - Decimal("135.00")
    assert _balance(engine, "1100") == Decimal("135.00")
    assert _balance(engine, "1195") == Decimal("-135.00") == provider_balance
    assert _balance(engine, "1195") - provider_balance == Decimal("0.00")
