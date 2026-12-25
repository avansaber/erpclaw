"""Two refunds of one payment that paid two invoices, and a refund dated before its payment, both kinds.

Made-up books (Acme Services, USD): Hooli owes INV-A 90.00 (2 x Support at 45.00, 1 Nov) and INV-B 135.00
(3 x Support, 5 Nov). One card payment of 225.00 on 15 Nov pays both, oldest first.
- Named: 45.00 back for INV-B. INV-A owes 0.00, INV-B owes 45.00.
- Asked: 50.00 back, no invoice named, and both still hold money of the payment (90.00 and 90.00): the engine
  asks which, with both as choices.
- All at once: the 180.00 that is left goes back with no question: INV-A owes 90.00, INV-B 135.00. Nothing is
  left to refund.
A credit note gives back at most what is paid on its invoice: after a refund of a payment that bounced later, the
invoice has paid less than its standing payments, and the credit is refused with the way on (the discount or the
write-off to undo first).
A refund dated 12 Nov of a payment of 15 Nov is refused by the provider's service and by the owner's own refund,
and both texts name 15 Nov 2026 as the first day that works.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core import door, ledger
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_sales import credit_services as cs

from sales_service_books import (_account_balance, _account_id, _collect, _invoice, _invoice_for, _party_id,
                                 _payment, _play, _refuse, _repay, books, caller)

_ = (books, caller)


def _two_paid(eng, owner, monkeypatch):
    first = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "2"}], "2026-11-01")
    second = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "3"}], "2026-11-05")
    _, posted = _collect(eng, owner, monkeypatch, [{
        "customer_id": _party_id(eng, "Hooli"), "amount": "225.00", "currency": "USD", "date": "2026-11-15",
        "account_id": _account_id(eng, "1195"), "mode": "oldest_first"}])
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    return first, second, posted["data"]["payments"][0]["number"]


def _item(payment, amount, account_id, day="2026-11-16", **over):
    return {"payment": payment, "amount": amount, "currency": "USD", "date": day, "account_id": account_id, **over}


def _owes(eng, *numbers):
    return [(_invoice(eng, n)["outstanding"], _invoice(eng, n)["status"]) for n in numbers]


def test_two_refunds_of_one_payment_for_two_invoices_named_asked_and_all_at_once(caller, monkeypatch):
    eng, owner = caller
    first, second, pay = _two_paid(eng, owner, monkeypatch)
    clearing = _account_id(eng, "1195")
    assert _owes(eng, first, second) == [(Decimal("0.00"), "paid"), (Decimal("0.00"), "paid")]

    _, posted = _repay(eng, owner, monkeypatch, [_item(pay, "45.00", clearing, invoice=second)])
    made = posted["data"]["refunds"][0]
    assert (made["invoice"], made["owes_after"], made["invoice_status"]) == (second, "45.00", "partly_paid")
    assert _owes(eng, first, second) == [(Decimal("0.00"), "paid"), (Decimal("45.00"), "partly_paid")]

    asked = _refuse(eng, owner, "caller_repay", {"items": [_item(pay, "50.00", clearing)]})
    assert (asked["code"], asked["text"]) == (
        "refund_which_invoice", f"{pay} paid {first} and {second}. Which one is the refund for?")
    assert asked["choices"] == [
        {"label": f"{first} (90.00 paid by {pay})", "fields": {"invoice": first}},
        {"label": f"{second} (90.00 paid by {pay})", "fields": {"invoice": second}}]

    card = door.act(eng, "caller_repay", {"items": [_item(pay, "180.00", clearing)]}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert _owes(eng, first, second) == [(Decimal("90.00"), "submitted"), (Decimal("135.00"), "submitted")]
    assert _payment(eng, pay)["status"] == "submitted"
    over = _refuse(eng, owner, "caller_repay", {"items": [_item(pay, "0.01", clearing)]})
    assert (over["code"], over["text"]) == (
        "refund_exceeds_payment", f"The refund of 0.01 USD is more than {pay}'s 0.00 USD left to refund.")


def test_a_provider_refund_before_its_payment_is_refused_with_the_first_day(caller, monkeypatch):
    eng, owner = caller
    first, second, pay = _two_paid(eng, owner, monkeypatch)
    refused = _refuse(eng, owner, "caller_repay", {"items": [
        _item(pay, "45.00", _account_id(eng, "1195"), day="2026-11-12", invoice=second)]})
    assert (refused["code"], refused["text"]) == (
        "refund_before_payment", f"{pay} came in on 15 Nov 2026. The first day for this refund is 15 Nov 2026.")
    assert _owes(eng, second) == [(Decimal("0.00"), "paid")]


def test_a_refund_by_hand_before_its_payment_is_refused_with_the_first_day(caller, monkeypatch):
    eng, owner = caller
    _, posted = _collect(eng, owner, monkeypatch, [{
        "customer_id": _party_id(eng, "Pied Piper"), "amount": "120.00", "currency": "USD", "date": "2026-11-15",
        "account_id": _account_id(eng, "1195"), "mode": "on_account"}])
    pay = posted["data"]["payments"][0]["number"]
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    refused = _refuse(eng, owner, "refund_customer", {"customer": "Pied Piper", "amount": "40.00",
                                                       "account": "1100", "date": "2026-11-12"})
    assert (refused["code"], refused["text"]) == (
        "refund_before_payment", f"{pay} came in on 15 Nov 2026. The first day for this refund is 15 Nov 2026.")
    assert _payment(eng, pay)["unallocated"] == Decimal("120.00")


def test_a_credit_note_gives_the_money_back_on_its_invoice(caller, monkeypatch):
    eng, owner = caller
    first, second, pay = _two_paid(eng, owner, monkeypatch)
    refused = door.act(eng, "create_credit_note", {"invoice": second, "items": [{"item": "Support", "quantity": "1"}]},
                       owner)
    assert refused["code"] == "refund_not_available", refused
    assert "send refund_from with the bank account" in refused["text"]
    card = door.act(eng, "create_credit_note", {"invoice": second, "items": [{"item": "Support", "quantity": "1"}],
                                                "refund_from": "1100"}, owner)
    assert card["kind"] == "card", card
    assert [r["value"] for r in card["rows"] if r["label"] == "Refund"] == ["Money back 45.00 from 1100 Bank."]
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"]["refund"].startswith("REF-")
    assert _owes(eng, first, second) == [(Decimal("0.00"), "paid"), (Decimal("0.00"), "paid")]
    assert (_payment(eng, pay)["status"], _payment(eng, pay)["unallocated"]) == ("submitted", Decimal("0.00"))


def test_a_credit_note_gives_back_no_more_than_is_paid_on_its_invoice(caller, monkeypatch):
    # INV 100.00. PAY-1 100.00 by card, 10.00 of it back (it stands on the invoice), 10.00 by hand, PAY-1 bounces
    # (owes 100.00), a discount of 10.00, 90.00 by hand: owes 0.00 with 90.00 paid. The credit of everything with
    # its money would give back 100.00 from the two payments that stand (90.00 and 10.00).
    eng, owner = caller
    number = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "1", "rate": "100.00"}])
    clearing = _account_id(eng, "1195")
    _, posted = _collect(eng, owner, monkeypatch, [{"customer_id": _party_id(eng, "Hooli"), "amount": "100.00",
                                                    "currency": "USD", "date": "2026-11-15", "account_id": clearing,
                                                    "mode": "invoice", "invoice": number}])
    first = posted["data"]["payments"][0]["number"]
    _repay(eng, owner, monkeypatch, [_item(first, "10.00", clearing)])
    _play(eng, owner, "record_payment", {"invoice": number, "amount": "10.00", "account": "1100"}, monkeypatch,
          "2026-11-16")
    _play(eng, owner, "reverse_payment", {"payment": first}, monkeypatch, "2026-11-17")
    _play(eng, owner, "apply_invoice_discount", {"invoice": number, "amount": "10.00"}, monkeypatch, "2026-11-17")
    _play(eng, owner, "record_payment", {"invoice": number, "amount": "90.00", "account": "1100"}, monkeypatch,
          "2026-11-18")
    assert _owes(eng, number) == [(Decimal("0.00"), "paid")]
    bank = _account_balance(eng, "1100")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-19")
    refused = _refuse(eng, owner, "create_credit_note", {"invoice": number, "everything": True, "refund_from": "1100"})
    assert (refused["code"], refused["text"]) == (
        "refund_exceeds_payment", f"{number} has 90.00 USD paid on it that can go back, less than the 100.00 USD "
        "this credit gives back. Undo the discount first."), refused
    assert refused["next_action"] == "reverse_discount", refused
    assert _owes(eng, number) == [(Decimal("0.00"), "paid")]
    assert _account_balance(eng, "1100") == bank


def test_a_credit_note_with_more_money_than_is_paid_names_the_write_off_to_undo(caller, monkeypatch):
    # INV 100.00, 10.00 written off, 90.00 by hand: paid. The credit of everything with its money is 100.00.
    eng, owner = caller
    number = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "1", "rate": "100.00"}])
    _play(eng, owner, "write_off_invoice", {"invoice": number, "amount": "10.00"}, monkeypatch, "2026-11-15")
    _play(eng, owner, "record_payment", {"invoice": number, "amount": "90.00", "account": "1100"}, monkeypatch,
          "2026-11-16")
    assert _owes(eng, number) == [(Decimal("0.00"), "paid")]
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-17")
    refused = _refuse(eng, owner, "create_credit_note", {"invoice": number, "everything": True, "refund_from": "1100"})
    assert (refused["code"], refused["text"]) == (
        "refund_exceeds_payment", f"{number} has 90.00 USD paid on it that can go back, less than the 100.00 USD "
        "this credit gives back. Undo the write-off first."), refused
    assert refused["next_action"] == "reverse_write_off", refused
    assert _owes(eng, number) == [(Decimal("0.00"), "paid")]



def test_a_credit_note_service_gives_back_no_more_than_is_paid_on_its_invoice(caller, monkeypatch):
    # INV 100.00. PAY-1 100.00 by card, 10.00 of it back, PAY-1 bounces (owes 110.00), a discount of 10.00, PAY-2
    # 100.00 by hand: owes 0.00 with 90.00 paid. PAY-2 paid 100.00 on it, but only 90.00 can go back.
    eng, owner = caller
    number = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "1", "rate": "100.00"}])
    clearing = _account_id(eng, "1195")
    _, posted = _collect(eng, owner, monkeypatch, [{"customer_id": _party_id(eng, "Hooli"), "amount": "100.00",
                                                    "currency": "USD", "date": "2026-11-15", "account_id": clearing,
                                                    "mode": "invoice", "invoice": number}])
    first = posted["data"]["payments"][0]["number"]
    _repay(eng, owner, monkeypatch, [_item(first, "10.00", clearing)])
    _play(eng, owner, "reverse_payment", {"payment": first}, monkeypatch, "2026-11-17")
    _play(eng, owner, "apply_invoice_discount", {"invoice": number, "amount": "10.00"}, monkeypatch, "2026-11-17")
    _, paid = _play(eng, owner, "record_payment", {"invoice": number, "amount": "100.00", "account": "1100"},
                    monkeypatch, "2026-11-18")
    second = paid["data"]["number"]
    assert _owes(eng, number) == [(Decimal("0.00"), "paid")]
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as refused:
            cs.preview_make_credit_note(ctx, cs.MakeCreditNoteIn(
                invoice=number, everything=True, operation_key="returned-support",
                refund={"payment": second, "account_id": ledger.account_by_number(ctx, "1100")["id"]}))
    assert (refused.value.code, str(refused.value)) == (
        "refund_exceeds_payment", f"{second} has 90.00 USD paid on {number} that can go back, less than 100.00.")
    assert (refused.value.data["amount"], refused.value.data["available"]) == ("100.00", "90.00")
