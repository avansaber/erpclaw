"""A refund or a chargeback of an invoice paid by hand is left out with words that say so; it stays staged.

Through the door on made-up books: the owner records the invoice's payment by hand, so no paid result of
the card payment is ever staged or posted. A refund of that charge then has no payment to post against.
While a paid result of the charge is staged the refund still waits for it; when none is, and nothing is open
on the invoice, the card leaves the row out with words that name the tool that records it by hand, and
refuses with the same words when it is the only staged row. A chargeback in another currency takes the day
and the rate of the one payment recorded by hand, and posts.
"""
from __future__ import annotations

from erpclaw_core import door

from erpclaw_payments import results as _results

from results_support import (DAY, add_customer, add_item, finding_row, ledger_lines, make_invoice,
                             plant_finding, plant_link, play, post_results, set_up_provider, stage)  # noqa: F401


def _words(invoice: str, refund: str) -> str:
    return (f"{invoice}: Its payment was recorded by hand, so ERPClaw cannot post this refund from the staged "
            f"results. Record it with record_hand_paid_refund for invoice {invoice} and refund {refund}. "
            "It stays in the staged results until then.")


def _paid_by_hand(engine, owner, monkeypatch, customer: str = "Hooli", amount: str = "135.00") -> tuple[str, str]:
    """An invoice for the customer, its pay link, and its whole amount recorded by hand into the bank; its
    number and its link."""
    number = make_invoice(engine, owner, customer, amount, monkeypatch)
    link_id = plant_link(engine, "stripe", number, customer, amount)
    play(engine, owner, "record_payment",
         {"invoice": number, "amount": amount, "method": "check", "account": "1100"}, DAY, monkeypatch)
    return number, link_id


def _books(engine, owner, monkeypatch) -> None:
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    set_up_provider(engine, "stripe")


def _values(card: dict, label: str) -> list[str]:
    return [row["value"] for row in card["rows"] if row["label"] == label]


def test_refund_of_a_hand_paid_invoice_is_left_out_beside_a_payment_that_posts(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    by_hand, _ = _paid_by_hand(engine, owner, monkeypatch)
    other = make_invoice(engine, owner, "Hooli", "90.00", monkeypatch)
    link_id = plant_link(engine, "stripe", other, "Hooli", "90.00")
    paid_id = plant_finding(engine, "stripe", "paid", "cs_201", "90.00", charge="ch_201", link_id=link_id,
                            invoice=other)
    refund_id = plant_finding(engine, "stripe", "refund", "re_202", "135.00", charge="ch_202", invoice=by_hand)
    card, posted = post_results(engine, owner)
    assert _values(card, "Refund") == [_words(by_hand, "re_202")], card["rows"]
    assert not any("waits for its payment" in row["value"] for row in card["rows"]), card["rows"]
    assert posted["data"] == {"posted": 1, "pending": []}
    assert finding_row(engine, paid_id)["state"] == "posted"
    assert finding_row(engine, refund_id)["state"] == "staged"


def test_only_a_refund_of_a_hand_paid_invoice_refuses_with_the_same_words(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    by_hand, _ = _paid_by_hand(engine, owner, monkeypatch)
    refund_id = plant_finding(engine, "stripe", "refund", "re_203", "135.00", charge="ch_203", invoice=by_hand)
    refused = door.act(engine, _results.NAME, {}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "nothing_to_post", refused
    assert refused["text"] == _words(by_hand, "re_203"), refused
    assert "There is nothing to post" not in refused["text"]
    assert finding_row(engine, refund_id)["state"] == "staged"


def test_refund_waits_while_a_paid_result_of_its_charge_is_staged(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    by_hand, link_id = _paid_by_hand(engine, owner, monkeypatch)
    plant_finding(engine, "stripe", "paid", "cs_204", "135.00", charge="ch_204", link_id=link_id,
                  invoice=by_hand)
    refund_id = plant_finding(engine, "stripe", "refund", "re_204", "135.00", charge="ch_204", invoice=by_hand)
    card = door.act(engine, _results.NAME, {}, owner)
    assert card["kind"] == "card", card
    assert any(value == f"{by_hand}: waits for its payment." for value in _values(card, "Refund")), card
    assert not any("recorded by hand" in value for value in _values(card, "Refund")), card
    assert finding_row(engine, refund_id)["state"] == "staged"


def test_refund_of_an_open_invoice_with_no_paid_result_still_waits(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    plant_finding(engine, "stripe", "refund", "re_205", "135.00", charge="ch_205", invoice=number)
    refused = door.act(engine, _results.NAME, {}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "nothing_to_post", refused
    assert refused["text"] == "There is nothing to post: no staged payment result can post today.", refused


def _gbp_paid_by_hand(engine, owner, monkeypatch) -> str:
    """A GBP invoice of 1,000.00 for Thames Optics, its pay link, and its whole amount recorded by hand."""
    play(engine, owner, "set_exchange_rate", {"currency": "GBP", "rate": "1.25", "date": DAY}, DAY, monkeypatch)
    add_customer(engine, owner, "Thames Optics", monkeypatch)
    add_item(engine, owner, "Widget", "1000.00", monkeypatch)
    set_up_provider(engine, "stripe")
    _, posted = play(engine, owner, "create_invoice",
                     {"customer": "Thames Optics", "currency": "GBP",
                      "items": [{"item": "Widget", "quantity": "1", "rate": "1000.00"}]}, DAY, monkeypatch)
    number = posted["data"]["number"]
    plant_link(engine, "stripe", number, "Thames Optics", "1000.00")
    play(engine, owner, "record_payment", {"invoice": number, "amount": "1000.00", "currency": "GBP",
                                           "method": "check", "account": "1100"}, DAY, monkeypatch)
    return number


def test_only_a_foreign_chargeback_of_a_hand_paid_invoice_posts_at_its_payment_rate(stage, monkeypatch):
    engine, owner = stage
    number = _gbp_paid_by_hand(engine, owner, monkeypatch)
    lost_id = plant_finding(engine, "stripe", "dispute_lost", "dp_206", "1000.00", charge="ch_206",
                            invoice=number, currency="GBP")
    card, posted = post_results(engine, owner)
    assert any("stays paid" in value for value in _values(card, "Chargeback")), card["rows"]
    assert sorted(ledger_lines(posted)) == [("1195", "credit", "1250.00", None),
                                            ("6320", "debit", "1250.00", None)]
    assert posted["data"] == {"posted": 1, "pending": []}
    assert finding_row(engine, lost_id)["state"] == "posted"


def test_foreign_chargeback_of_a_hand_paid_invoice_posts_beside_a_payment(stage, monkeypatch):
    engine, owner = stage
    number = _gbp_paid_by_hand(engine, owner, monkeypatch)
    add_customer(engine, owner, "Hooli", monkeypatch)
    other = make_invoice(engine, owner, "Hooli", "90.00", monkeypatch)
    link_id = plant_link(engine, "stripe", other, "Hooli", "90.00")
    paid_id = plant_finding(engine, "stripe", "paid", "cs_207", "90.00", charge="ch_207", link_id=link_id,
                            invoice=other)
    lost_id = plant_finding(engine, "stripe", "dispute_lost", "dp_208", "1000.00", charge="ch_208",
                            invoice=number, currency="GBP")
    card, posted = post_results(engine, owner)
    assert not any("recorded by hand" in value for value in _values(card, "Chargeback")), card["rows"]
    assert posted["data"] == {"posted": 2, "pending": []}
    assert finding_row(engine, paid_id)["state"] == "posted"
    assert finding_row(engine, lost_id)["state"] == "posted"
