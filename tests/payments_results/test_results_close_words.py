"""A staged refund or chargeback that cannot post says how its invoice closed.

Through the door on made-up books, as in the hand-paid tests: the invoice is not open, so the row is
left out and stays staged. When only payments stand the words are the hand-paid words; a credit note,
a discount, a write-off, a cancel, a draft or a number no invoice has each get their own words, and a
payment standing beside a credit note is named with both.
"""
from __future__ import annotations

from erpclaw_core import door

from erpclaw_payments import results as _results

from results_support import (DAY, add_customer, add_item, finding_row, make_invoice, plant_finding,
                             plant_link, play, post_results, set_up_provider, stage)  # noqa: F401


def _books(engine, owner, monkeypatch) -> None:
    add_customer(engine, owner, "Hooli", monkeypatch)
    add_item(engine, owner, "Widget", "45.00", monkeypatch)
    set_up_provider(engine, "stripe")


def _invoice_135(engine, owner, monkeypatch) -> str:
    """Three Widgets at 45.00: an invoice of 135.00."""
    _, posted = play(engine, owner, "create_invoice",
                     {"customer": "Hooli", "items": [{"item": "Widget", "quantity": "3"}]},
                     DAY, monkeypatch)
    return posted["data"]["number"]


def _refund(engine, invoice: str, object_id: str = "re_301", charge: str = "ch_301") -> str:
    return plant_finding(engine, "stripe", "refund", object_id, "135.00", charge=charge, invoice=invoice)


def _posting_companion(engine, owner, monkeypatch, object_id: str, charge: str) -> str:
    """Another invoice with a staged payment that posts, so the results card is shown."""
    other = make_invoice(engine, owner, "Hooli", "90.00", monkeypatch)
    link_id = plant_link(engine, "stripe", other, "Hooli", "90.00")
    return plant_finding(engine, "stripe", "paid", object_id, "90.00", charge=charge, link_id=link_id,
                         invoice=other)


def _values(card: dict, label: str) -> list[str]:
    return [row["value"] for row in card["rows"] if row["label"] == label]


def _only_refusal(engine, owner) -> dict:
    refused = door.act(engine, _results.NAME, {}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "nothing_to_post", refused
    return refused


def test_closed_by_a_credit_note_names_the_credit_note(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = _invoice_135(engine, owner, monkeypatch)
    _, credited = play(engine, owner, "create_credit_note",
                       {"invoice": number, "everything": True}, DAY, monkeypatch)
    credit_number = credited["data"]["number"]
    paid_id = _posting_companion(engine, owner, monkeypatch, "cs_301", "ch_311")
    refund_id = _refund(engine, number)
    card, posted = post_results(engine, owner)
    words = _values(card, "Refund")
    assert len(words) == 1, card["rows"]
    assert words[0].startswith(f"{number}: "), words
    assert words[0].endswith("It stays in the staged results."), words
    assert credit_number in words[0] and "135.00" in words[0], words
    assert "recorded by hand" not in words[0], words
    assert posted["data"] == {"posted": 1, "pending": []}
    assert finding_row(engine, paid_id)["state"] == "posted"
    assert finding_row(engine, refund_id)["state"] == "staged"


def test_discounted_to_zero_names_the_discount(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = _invoice_135(engine, owner, monkeypatch)
    play(engine, owner, "apply_invoice_discount", {"invoice": number, "amount": "135.00"}, DAY, monkeypatch)
    refund_id = _refund(engine, number)
    refused = _only_refusal(engine, owner)
    assert "discount" in refused["text"] and "135.00" in refused["text"], refused
    assert "recorded by hand" not in refused["text"], refused
    assert finding_row(engine, refund_id)["state"] == "staged"


def test_written_off_names_the_write_off(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = _invoice_135(engine, owner, monkeypatch)
    play(engine, owner, "write_off_invoice", {"invoice": number}, DAY, monkeypatch)
    refund_id = _refund(engine, number)
    refused = _only_refusal(engine, owner)
    assert "write-off" in refused["text"] and "135.00" in refused["text"], refused
    assert "recorded by hand" not in refused["text"], refused
    assert finding_row(engine, refund_id)["state"] == "staged"


def test_cancelled_invoice_says_it_is_cancelled(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = _invoice_135(engine, owner, monkeypatch)
    play(engine, owner, "cancel_invoice", {"invoice": number}, DAY, monkeypatch)
    refund_id = _refund(engine, number)
    refused = _only_refusal(engine, owner)
    assert "cancelled" in refused["text"], refused
    assert refused["text"].startswith(f"{number}: "), refused
    assert refused["text"].endswith("It stays in the staged results."), refused
    assert "recorded by hand" not in refused["text"], refused
    assert finding_row(engine, refund_id)["state"] == "staged"


def test_a_payment_and_a_credit_note_are_both_named(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    number = _invoice_135(engine, owner, monkeypatch)
    _, paid = play(engine, owner, "record_payment",
                   {"invoice": number, "amount": "90.00", "method": "check", "account": "1100"},
                   DAY, monkeypatch)
    payment_number = paid["data"]["number"]
    _, credited = play(engine, owner, "create_credit_note",
                       {"invoice": number, "items": [{"item": "Widget", "quantity": "1"}]},
                       DAY, monkeypatch)
    credit_number = credited["data"]["number"]
    refund_id = _refund(engine, number)
    refused = _only_refusal(engine, owner)
    assert payment_number in refused["text"] and "90.00" in refused["text"], refused
    assert credit_number in refused["text"] and "45.00" in refused["text"], refused
    assert refused["text"].endswith("It stays in the staged results."), refused
    assert finding_row(engine, refund_id)["state"] == "staged"


def test_a_number_no_invoice_has_says_so(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    refund_id = _refund(engine, "INV-2026-09999")
    refused = _only_refusal(engine, owner)
    assert "INV-2026-09999" in refused["text"], refused
    assert "no invoice of these books has that number" in refused["text"], refused
    assert refused["text"].endswith("It stays in the staged results."), refused
    assert finding_row(engine, refund_id)["state"] == "staged"


def test_a_draft_invoice_says_it_is_a_draft(stage, monkeypatch):
    engine, owner = stage
    _books(engine, owner, monkeypatch)
    _, posted = play(engine, owner, "create_invoice",
                     {"customer": "Hooli", "submit": False,
                      "items": [{"item": "Widget", "quantity": "3"}]}, DAY, monkeypatch)
    number = posted["data"]["number"]
    refund_id = _refund(engine, number)
    refused = _only_refusal(engine, owner)
    assert "draft" in refused["text"], refused
    assert refused["text"].startswith(f"{number}: "), refused
    assert refused["text"].endswith("It stays in the staged results."), refused
    assert finding_row(engine, refund_id)["state"] == "staged"


def test_a_foreign_chargeback_of_a_cancelled_invoice_says_it_is_cancelled(stage, monkeypatch):
    engine, owner = stage
    play(engine, owner, "set_exchange_rate", {"currency": "GBP", "rate": "1.25", "date": DAY}, DAY,
         monkeypatch)
    add_customer(engine, owner, "Thames Optics", monkeypatch)
    add_item(engine, owner, "Widget", "1000.00", monkeypatch)
    set_up_provider(engine, "stripe")
    _, posted = play(engine, owner, "create_invoice",
                     {"customer": "Thames Optics", "currency": "GBP",
                      "items": [{"item": "Widget", "quantity": "1", "rate": "1000.00"}]}, DAY, monkeypatch)
    number = posted["data"]["number"]
    play(engine, owner, "cancel_invoice", {"invoice": number}, DAY, monkeypatch)
    lost_id = plant_finding(engine, "stripe", "dispute_lost", "dp_302", "1000.00", charge="ch_302",
                            invoice=number, currency="GBP")
    refused = _only_refusal(engine, owner)
    assert "cancelled" in refused["text"], refused
    assert refused["text"].startswith(f"{number}: "), refused
    assert refused["text"].endswith("It stays in the staged results."), refused
    assert finding_row(engine, lost_id)["state"] == "staged"
