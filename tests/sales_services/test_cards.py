"""The payment cards keep today's results: recording, reversing and refunding through the door."""
from __future__ import annotations

from decimal import Decimal

from sales_service_books import (_invoice, _invoice_for, _payment, _play, books)

_ = books


def test_record_reverse_and_refund_cards(books, monkeypatch):
    eng, owner = books
    inv = _invoice_for(eng, owner, monkeypatch, "Hooli",
                       [{"item": "Support", "quantity": "4"}], "2026-11-10")
    card, posted = _play(eng, owner, "record_payment",
                         {"customer": "Hooli", "amount": "270.00", "invoice": inv,
                          "account": "1100", "method": "transfer"},
                         monkeypatch)
    assert card["title"] == "Record a customer payment"
    pay = posted["data"]["number"]
    assert pay.startswith("PAY-2026-")
    assert _invoice(eng, inv)["status"] == "paid"
    assert _payment(eng, pay)["unallocated"] == Decimal("90.00")
    card, posted = _play(eng, owner, "refund_customer",
                         {"customer": "Hooli", "amount": "90.00", "account": "1100"},
                         monkeypatch)
    assert card["title"] == "Refund a customer"
    assert posted["data"]["number"].startswith("REF-2026-")
    assert _payment(eng, pay)["unallocated"] == Decimal("0.00")
    card, posted = _play(eng, owner, "reverse_payment", {"payment": pay}, monkeypatch)
    assert posted["text"].startswith(f"Reversed {pay} (")
    assert (_invoice(eng, inv)["status"], _invoice(eng, inv)["outstanding"]) == (
        "submitted", Decimal("180.00"))
