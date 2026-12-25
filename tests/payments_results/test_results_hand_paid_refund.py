"""A staged refund of an invoice paid by hand is recorded once, against the payment the owner recorded.

Through the door on made-up books: the owner records the invoice's payment by hand into the bank, so no
paid result of the card payment is ever staged. The provider's refund of that charge is planted staged.
`record_hand_paid_refund` takes it off the hand payment, out of the account that payment went into, through
the sales refund service: the refund stands on the invoice, which owes it again, and the payment stays as it
is. The row is then posted and never shows on the results card again.
"""
from __future__ import annotations

from erpclaw_core import door

from erpclaw_payments import hand_refunds as _tool
from erpclaw_payments import results as _results
from erpclaw_payments import staged as _staged

from results_support import (DAY, add_customer, add_item, finding_row, invoice_row, ledger_lines,
                             make_invoice, plant_finding, plant_link, play, set_up_provider, stage)  # noqa: F401


def _books(engine, owner, monkeypatch) -> None:
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    set_up_provider(engine, "stripe")


def _paid_by_hand(engine, owner, monkeypatch, amount: str = "135.00") -> tuple[str, str]:
    """An invoice for Hooli and its whole amount recorded by hand into 1100: its number and the payment's."""
    number = make_invoice(engine, owner, "Hooli", amount, monkeypatch)
    plant_link(engine, "stripe", number, "Hooli", amount)
    _, paid = play(engine, owner, "record_payment",
                   {"invoice": number, "amount": amount, "method": "check", "account": "1100"}, DAY, monkeypatch)
    return number, paid["data"]["number"]


def _record(engine, owner, fields: dict):
    card = door.act(engine, _tool.NAME, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refused(engine, owner, fields: dict) -> dict:
    refused = door.act(engine, _tool.NAME, dict(fields), owner)
    assert refused["kind"] == "refusal", refused
    return refused


def _values(card: dict, label: str) -> list[str]:
    return [row["value"] for row in card["rows"] if row["label"] == label]


def test_a_whole_refund_stands_on_the_invoice_out_of_the_payments_own_account(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number, payment = _paid_by_hand(engine, owner, monkeypatch)
    refund_id = plant_finding(engine, "stripe", "refund", "re_401", "135.00", charge="ch_401", invoice=number)
    card, posted = _record(engine, owner, {"invoice": number.lower()})
    text = " ".join(row["value"] for row in card["rows"])
    assert number in text and payment in text and "1100" in text and "re_401" in text, card["rows"]
    assert "15 Nov 2026" in " ".join(_values(card, "Date")), card["rows"]
    assert _values(card, "Effect") == [f"{number} owes 135.00 again."], card["rows"]
    assert sorted(ledger_lines(posted)) == [("1100", "credit", "135.00", None),
                                            ("1200", "debit", "135.00", "Hooli")]
    invoice = invoice_row(engine, number)
    assert (invoice["status"], str(invoice["outstanding"])) == ("submitted", "135.00")
    row = finding_row(engine, refund_id)
    refund = posted["data"]["refund_number"]
    assert (row["state"], row["posted_ref"]) == ("posted", refund), row
    assert "reversed" not in posted["data"] and "new_payment" not in posted["data"]
    assert posted["text"] == f"Recorded refund re_401 of 135.00 USD on {number}. {number} owes 135.00, open."


def test_a_part_refund_stands_on_the_invoice_and_the_payment_stays(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number, payment = _paid_by_hand(engine, owner, monkeypatch)
    refund_id = plant_finding(engine, "stripe", "refund", "re_401", "35.00", charge="ch_401", invoice=number)
    card, posted = _record(engine, owner, {"invoice": number})
    assert _values(card, "Effect") == [f"{number} owes 35.00 again."], card["rows"]
    assert sorted(ledger_lines(posted)) == [("1100", "credit", "35.00", None), ("1200", "debit", "35.00", "Hooli")]
    invoice = invoice_row(engine, number)
    assert (invoice["status"], str(invoice["outstanding"])) == ("partly_paid", "35.00")
    assert "new_payment" not in posted["data"]
    assert posted["data"]["invoice_status"] == "partly_paid"
    assert finding_row(engine, refund_id)["state"] == "posted"


def test_a_second_record_is_refused_and_the_row_leaves_every_list(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number, _ = _paid_by_hand(engine, owner, monkeypatch)
    plant_finding(engine, "stripe", "refund", "re_401", "135.00", charge="ch_401", invoice=number)
    _record(engine, owner, {"invoice": number})
    again = _refused(engine, owner, {"invoice": number})
    assert again["code"] == "no_staged_refund", again
    nothing = door.act(engine, _results.NAME, {}, owner)
    assert nothing["kind"] == "refusal", nothing
    assert nothing["code"] == "nothing_to_post", nothing
    assert nothing["text"] == "There is nothing to post: no staged payment result can post today.", nothing
    listed = door.act(engine, "list_provider_results", {}, owner)
    assert listed["data"]["results"] == [], listed
    with engine.begin() as conn:
        from erpclaw_core.common import company_ctx

        ctx = company_ctx(conn)
        assert _staged.due_work_fn(ctx, _staged.DueWorkIn())["summary"] == "No payment results to post."


def test_an_invoice_no_payment_stands_on_gets_the_close_words(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    _, credited = play(engine, owner, "create_credit_note", {"invoice": number, "everything": True},
                       DAY, monkeypatch)
    refund_id = plant_finding(engine, "stripe", "refund", "re_401", "135.00", charge="ch_401", invoice=number)
    refused = _refused(engine, owner, {"invoice": number})
    assert refused["code"] == "no_standing_payment", refused
    words = door.act(engine, _results.NAME, {}, owner)
    assert words["kind"] == "refusal", words
    assert refused["text"] == words["text"], (refused, words)
    assert credited["data"]["number"] in refused["text"], refused
    assert finding_row(engine, refund_id)["state"] == "staged"


def test_an_unknown_invoice_is_refused(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    plant_finding(engine, "stripe", "refund", "re_401", "135.00", charge="ch_401", invoice="INV-2026-09999")
    refused = _refused(engine, owner, {"invoice": "INV-2026-09999"})
    assert refused["code"] == "invoice_unknown", refused
    assert "INV-2026-09999" in refused["text"], refused


def test_two_staged_refunds_and_none_named_ask_which(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number, _ = _paid_by_hand(engine, owner, monkeypatch)
    plant_finding(engine, "stripe", "refund", "re_401", "35.00", charge="ch_401", invoice=number)
    plant_finding(engine, "stripe", "refund", "re_402", "20.00", charge="ch_401", invoice=number)
    refused = _refused(engine, owner, {"invoice": number})
    assert refused["code"] == "refund_ambiguous", refused
    assert [choice["fields"] for choice in refused["choices"]] == [{"refund": "re_401"}, {"refund": "re_402"}]
    _, posted = _record(engine, owner, {"invoice": number, "refund": "re_402"})
    assert sorted(ledger_lines(posted)) == [("1100", "credit", "20.00", None), ("1200", "debit", "20.00", "Hooli")]


def test_two_payments_and_none_named_ask_which(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = make_invoice(engine, owner, "Hooli", "135.00", monkeypatch)
    numbers = []
    for amount in ("100.00", "35.00"):
        _, paid = play(engine, owner, "record_payment",
                       {"invoice": number, "amount": amount, "method": "check", "account": "1100"},
                       DAY, monkeypatch)
        numbers.append(paid["data"]["number"])
    plant_finding(engine, "stripe", "refund", "re_401", "35.00", charge="ch_401", invoice=number)
    refused = _refused(engine, owner, {"invoice": number})
    assert refused["code"] == "payment_ambiguous", refused
    assert [choice["fields"] for choice in refused["choices"]] == [{"payment": n} for n in numbers]
    _, posted = _record(engine, owner, {"invoice": number, "payment": numbers[1]})
    assert posted["data"]["payment"] == numbers[1] and "reversed" not in posted["data"]
    assert sorted(ledger_lines(posted)) == [("1100", "credit", "35.00", None),
                                            ("1200", "debit", "35.00", "Hooli")]


def test_a_foreign_hand_payment_is_not_offered_and_is_refused(stage, monkeypatch):
    engine, owner = stage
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
    refund_id = plant_finding(engine, "stripe", "refund", "re_403", "1000.00", charge="ch_403", invoice=number,
                              currency="GBP")
    words = door.act(engine, _results.NAME, {}, owner)
    assert words["kind"] == "refusal", words
    assert _tool.NAME not in words["text"], words
    assert "another currency is not in ERPClaw yet" in words["text"], words
    refused = _refused(engine, owner, {"invoice": number})
    assert refused["code"] == "foreign_refund_unsupported", refused
    assert finding_row(engine, refund_id)["state"] == "staged"
