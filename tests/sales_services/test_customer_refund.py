"""A customer refund through another plugin's card: a refund of money on an invoice stands on that invoice, which
owes it again, and the payment stays as it is; a refund of a payment on account posts one refund from its credit."""
from __future__ import annotations

import json
from decimal import Decimal

import pytest

from erpclaw_core import door
from erpclaw_core.common import Refusal

from sales_caller_plugin import CALLER
from sales_service_books import (_account_balance, _account_id, _audit_rows, _collect, _invoice,
                                 _invoice_for, _party_id, _payment, _posting_lines, _preview, _refund,
                                 _refund_allocations, _repay, _refuse, _service_input, books, caller)

_ = (books, caller)


def _paid(eng, owner, monkeypatch, customer, items, amount, account="1195", day="2026-11-15"):
    """A submitted invoice fully paid through the caller; returns (invoice, payment) numbers."""
    inv = _invoice_for(eng, owner, monkeypatch, customer, items, "2026-11-10")
    _, posted = _collect(eng, owner, monkeypatch, [{
        "customer_id": _party_id(eng, customer), "amount": amount, "currency": "USD", "date": day,
        "account_id": _account_id(eng, account), "mode": "invoice", "invoice": inv,
        "method": "card", "reference": "pi-1"}])
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    return inv, posted["data"]["payments"][0]["number"]


def _item(payment, amount, account_id, **over):
    item = {"payment": payment, "amount": amount, "currency": "USD", "date": "2026-11-16",
            "account_id": account_id}
    item.update(over)
    return item


def test_full_refund_stands_on_the_invoice(caller, monkeypatch):
    eng, owner = caller
    inv, pay = _paid(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "3"}], "135.00")
    clearing, hooli = _account_id(eng, "1195"), _party_id(eng, "Hooli")
    item = _item(pay, "135.00", clearing, method="card", reference="re-104")
    seen = _preview(eng, "sales.preview_customer_refund", _service_input(item))
    assert seen["path"] == "invoice"
    assert (seen["invoice"], seen["owes_after"], seen["status_after"]) == (inv, "135.00", "submitted")
    assert seen["rows"] == [{"invoice": inv, "amount": "135.00", "owes_after": "135.00",
                             "status_after": "submitted"}]
    assert seen["lines"] == [
        {"account_number": "1200", "account_name": "Accounts Receivable", "debit": "135.00",
         "credit": "0", "party": "Hooli"},
        {"account_number": "1195", "account_name": "Stripe Clearing", "debit": "0", "credit": "135.00",
         "party": ""}]
    rows = {tuple(r) for r in seen["read_set"]}
    inv_row = _invoice(eng, inv)
    assert rows >= {("sales_payment", _payment(eng, pay)["id"]), ("sales_invoice", inv_row["id"]),
                    ("party", hooli), ("account", clearing)}
    _, posted = _repay(eng, owner, monkeypatch, [item])
    made = posted["data"]["refunds"][0]
    assert made["refund_number"].startswith("REF-2026-")
    assert {k: made[k] for k in ("invoice", "owes_after", "invoice_status")} == {
        "invoice": inv, "owes_after": "135.00", "invoice_status": "submitted"}
    assert "reversed" not in made and "new_payment" not in made
    assert [p["voucher_type"] for p in posted["ledger"]] == ["sales_refund"]
    assert (_invoice(eng, inv)["status"], _invoice(eng, inv)["outstanding"]) == (
        "submitted", Decimal("135.00"))
    assert _payment(eng, pay)["status"] == "submitted"
    allocs = _refund_allocations(eng, _refund(eng, made["refund_number"])["id"])
    assert [(a["amount"], a["invoice_id"]) for a in allocs] == [(Decimal("135.00"), inv_row["id"])]
    shown = door.act(eng, "list_invoices", {"customer": "Hooli", "status": "open"}, owner)
    assert shown["kind"] == "read" and shown["data"]["count"] == 1, shown
    assert inv in shown["text"] and "135.00" in shown["text"]
    assert _account_balance(eng, "1195") == Decimal("0")


def test_part_refund_stands_on_the_invoice(caller, monkeypatch):
    eng, owner = caller
    inv, pay = _paid(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "3"}], "135.00")
    clearing = _account_id(eng, "1195")
    item = _item(pay, "50.00", clearing, method="card", reference="re-50")
    seen = _preview(eng, "sales.preview_customer_refund", _service_input(item))
    assert (seen["path"], seen["invoice"], seen["owes_after"], seen["status_after"]) == (
        "invoice", inv, "50.00", "partly_paid")
    assert "rest" not in seen and len(seen["lines"]) == 2
    _, posted = _repay(eng, owner, monkeypatch, [item])
    made = posted["data"]["refunds"][0]
    assert made["invoice_status"] == "partly_paid" and "new_payment" not in made
    assert [p["voucher_type"] for p in posted["ledger"]] == ["sales_refund"]
    assert (_invoice(eng, inv)["status"], _invoice(eng, inv)["outstanding"]) == (
        "partly_paid", Decimal("50.00"))
    assert (_payment(eng, pay)["status"], _payment(eng, pay)["unallocated"]) == ("submitted", Decimal("0.00"))
    assert _account_balance(eng, "1195") == Decimal("85.00")


def test_refund_from_payment_credit_posts_one_refund(caller, monkeypatch):
    eng, owner = caller
    _invoice_for(eng, owner, monkeypatch, "Pied Piper", [{"item": "License", "quantity": "1"}])
    piper, clearing = _party_id(eng, "Pied Piper"), _account_id(eng, "1195")
    _, posted = _collect(eng, owner, monkeypatch, [{
        "customer_id": piper, "amount": "120.00", "currency": "USD", "date": "2026-11-15",
        "account_id": clearing, "mode": "on_account", "method": "card", "reference": "pi-103"}])
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    pay = posted["data"]["payments"][0]["number"]
    item = _item(pay, "40.00", clearing, method="card", reference="re-40")
    seen = _preview(eng, "sales.preview_customer_refund", _service_input(item))
    assert seen["path"] == "credit"
    assert "invoice" not in seen
    assert seen["lines"] == [
        {"account_number": "1200", "account_name": "Accounts Receivable", "debit": "40.00",
         "credit": "0", "party": "Pied Piper"},
        {"account_number": "1195", "account_name": "Stripe Clearing", "debit": "0", "credit": "40.00",
         "party": ""}]
    _, posted = _repay(eng, owner, monkeypatch, [item])
    made = posted["data"]["refunds"][0]
    assert made["refund_number"].startswith("REF-2026-")
    assert len(posted["ledger"]) == 1 and posted["ledger"][0]["voucher_type"] == "sales_refund"
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"])
            for ln in posted["ledger"][0]["lines"]] == [
        ("1200", "debit", "40.00", "Pied Piper"), ("1195", "credit", "40.00", None)]
    refund = _refund(eng, made["refund_number"])
    assert (refund["amount"], refund["method"], refund["reference"]) == (
        Decimal("40.00"), "card", "re-40")
    allocs = _refund_allocations(eng, refund["id"])
    assert [(a["amount"], a["payment_id"]) for a in allocs] == [
        (Decimal("40.00"), _payment(eng, pay)["id"])]
    assert _payment(eng, pay)["unallocated"] == Decimal("80.00")
    audit = _audit_rows(eng, "make_customer_refund", refund["id"])
    assert len(audit) == 1
    assert json.loads(audit[0]["detail"]) == {"number": made["refund_number"], "calling_plugin": CALLER}


def test_refund_above_payment_refuses(caller, monkeypatch):
    eng, owner = caller
    _, pay = _paid(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "3"}], "135.00")
    clearing = _account_id(eng, "1195")
    item = _item(pay, "140.00", clearing)
    refused = _refuse(eng, owner, "caller_repay", {"items": [item]})
    assert (refused["code"], refused["text"]) == (
        "refund_exceeds_payment",
        f"The refund of 140.00 USD is more than {pay}'s 135.00 USD left to refund.")
    with pytest.raises(Refusal) as exc:
        _preview(eng, "sales.preview_customer_refund", _service_input(item))
    assert exc.value.code == "refund_exceeds_payment"


def test_refund_across_two_invoices_asks_which(caller, monkeypatch):
    eng, owner = caller
    first = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "2"}], "2026-11-01")
    second = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "3"}], "2026-11-05")
    hooli, clearing = _party_id(eng, "Hooli"), _account_id(eng, "1195")
    _, posted = _collect(eng, owner, monkeypatch, [{
        "customer_id": hooli, "amount": "225.00", "currency": "USD", "date": "2026-11-15",
        "account_id": clearing, "mode": "oldest_first"}])
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    pay = posted["data"]["payments"][0]["number"]
    assert _payment(eng, pay)["unallocated"] == Decimal("0.00")
    refused = _refuse(eng, owner, "caller_repay", {"items": [_item(pay, "50.00", clearing)]})
    assert (refused["code"], refused["text"]) == (
        "refund_which_invoice", f"{pay} paid {first} and {second}. Which one is the refund for?")


def test_refund_after_earlier_refund_stands_on_the_invoice(caller, monkeypatch):
    eng, owner = caller
    inv = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "2"}])
    hooli, clearing = _party_id(eng, "Hooli"), _account_id(eng, "1195")
    _, posted = _collect(eng, owner, monkeypatch, [{
        "customer_id": hooli, "amount": "110.00", "currency": "USD", "date": "2026-11-15",
        "account_id": clearing, "mode": "oldest_first"}])
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    pay = posted["data"]["payments"][0]["number"]
    assert _payment(eng, pay)["unallocated"] == Decimal("20.00")
    _repay(eng, owner, monkeypatch, [_item(pay, "20.00", clearing)])
    _, posted = _repay(eng, owner, monkeypatch, [_item(pay, "50.00", clearing)])
    assert posted["data"]["refunds"][0]["owes_after"] == "50.00"
    assert (_invoice(eng, inv)["status"], _invoice(eng, inv)["outstanding"]) == ("partly_paid", Decimal("50.00"))


def test_foreign_refund_refuses(caller, monkeypatch):
    eng, owner = caller
    _, pay = _paid(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "3"}], "135.00")
    clearing = _account_id(eng, "1195")
    item = _item(pay, "50.00", clearing)
    item["currency"] = "EUR"
    refused = _refuse(eng, owner, "caller_repay", {"items": [item]})
    assert (refused["code"], refused["text"]) == (
        "foreign_refund_unsupported", "A refund of credit in a foreign currency is not in ERPClaw yet.")


def test_reversed_payment_refuses_already_reversed(caller, monkeypatch):
    eng, owner = caller
    _, pay = _paid(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "3"}], "135.00")
    clearing = _account_id(eng, "1195")
    card = door.act(eng, "reverse_payment", {"payment": pay}, owner)
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    refused = _refuse(eng, owner, "caller_repay", {"items": [_item(pay, "10.00", clearing)]})
    assert (refused["code"], refused["text"]) == ("already_reversed", f"{pay} is already reversed.")
