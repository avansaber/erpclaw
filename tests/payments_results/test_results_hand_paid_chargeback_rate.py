"""A lost dispute in another currency of an invoice paid by hand posts at its hand payment's rate.

Through the door on made-up books: a GBP invoice of 1,000.00 at 1.25 on its day, paid by hand at that rate.
No paid result of the card charge is staged, so the chargeback takes the day and the rate of the one payment
standing on the invoice: the chargeback and its fee from clearing, and the invoice stays paid. With two
payments standing, it cannot tell whose rate, and stays staged with words that say so.
"""
from __future__ import annotations

from erpclaw_core import door

from erpclaw_payments import results as _results

from results_support import (DAY, add_customer, add_item, finding_row, invoice_row, ledger_lines,
                             plant_finding, plant_link, play, post_results, set_up_provider, stage)  # noqa: F401


def _gbp_invoice(engine, owner, monkeypatch) -> str:
    play(engine, owner, "set_exchange_rate", {"currency": "GBP", "rate": "1.25", "date": DAY}, DAY, monkeypatch)
    add_customer(engine, owner, "Thames Optics", monkeypatch)
    add_item(engine, owner, "Widget", "1000.00", monkeypatch)
    set_up_provider(engine, "stripe")
    _, posted = play(engine, owner, "create_invoice",
                     {"customer": "Thames Optics", "currency": "GBP",
                      "items": [{"item": "Widget", "quantity": "1", "rate": "1000.00"}]}, DAY, monkeypatch)
    number = posted["data"]["number"]
    plant_link(engine, "stripe", number, "Thames Optics", "1000.00")
    return number


def _pay(engine, owner, monkeypatch, number: str, amount: str) -> str:
    _, paid = play(engine, owner, "record_payment", {"invoice": number, "amount": amount, "currency": "GBP",
                                                     "method": "check", "account": "1100"}, DAY, monkeypatch)
    return paid["data"]["number"]


def test_a_foreign_chargeback_of_a_hand_paid_invoice_posts_at_its_payment_rate(stage, monkeypatch):
    engine, owner = stage
    number = _gbp_invoice(engine, owner, monkeypatch)
    _pay(engine, owner, monkeypatch, number, "1000.00")
    lost_id = plant_finding(engine, "stripe", "dispute_lost", "dp_402", "1000.00", charge="ch_402", fee="15.00",
                            invoice=number, currency="GBP")
    card, posted = post_results(engine, owner)
    chargeback = [row["value"] for row in card["rows"] if row["label"] == "Chargeback"]
    assert chargeback and "1,250.00" in chargeback[0] and "stays paid" in chargeback[0], card["rows"]
    assert sorted(ledger_lines(posted)) == [("1195", "credit", "1250.00", None),
                                            ("1195", "credit", "18.75", None),
                                            ("6310", "debit", "18.75", None),
                                            ("6320", "debit", "1250.00", None)]
    assert finding_row(engine, lost_id)["state"] == "posted"
    assert invoice_row(engine, number)["status"] == "paid"


def test_a_foreign_chargeback_with_two_hand_payments_stays_staged_and_says_so(stage, monkeypatch):
    engine, owner = stage
    number = _gbp_invoice(engine, owner, monkeypatch)
    first = _pay(engine, owner, monkeypatch, number, "600.00")
    second = _pay(engine, owner, monkeypatch, number, "400.00")
    lost_id = plant_finding(engine, "stripe", "dispute_lost", "dp_402", "1000.00", charge="ch_402", fee="15.00",
                            invoice=number, currency="GBP")
    refused = door.act(engine, _results.NAME, {}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "nothing_to_post", refused
    assert refused["text"] == (f"{number}: 2 payments stand on it ({first}, {second}), so ERPClaw cannot tell "
                               "which payment's rate this chargeback takes. It stays in the staged results."), refused
    assert finding_row(engine, lost_id)["state"] == "staged"
