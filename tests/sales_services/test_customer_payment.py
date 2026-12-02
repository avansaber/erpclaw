"""A customer payment through another plugin's card: into a clearing account for a named invoice, oldest first
from a bank line, or on account with no invoice touched."""
from __future__ import annotations

import json
from decimal import Decimal

import pytest

from erpclaw_core import door
from erpclaw_core.common import Refusal

from sales_caller_plugin import CALLER
from sales_service_books import (CLEARING_TYPE, _account, _account_id, _audit_rows, _collect, _freeze,
                                 _invoice, _invoice_for, _party_id, _payment, _posting_lines, _preview,
                                 _refuse, _service_input, books, caller)

_ = (books, caller)


def _item(customer_id, amount, account_id, mode, **over):
    item = {"customer_id": customer_id, "amount": amount, "currency": "USD", "date": "2026-11-15",
            "account_id": account_id, "mode": mode}
    item.update(over)
    return item


def test_payment_into_clearing_pays_named_invoice(caller, monkeypatch):
    eng, owner = caller
    inv = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "3"}])
    hooli, clearing, receivable = _party_id(eng, "Hooli"), _account_id(eng, "1195"), _account_id(eng, "1200")
    item = _item(hooli, "135.00", clearing, "invoice", invoice=inv, method="card", reference="pi-100")
    seen = _preview(eng, "sales.preview_customer_payment", _service_input(item))
    assert seen["allocations"] == [{"number": inv, "amount": "135.00"}]
    assert seen["unallocated"] == "0.00"
    assert seen["possible_repeats"] == []
    assert seen["lines"] == [
        {"account_number": "1195", "account_name": "Stripe Clearing", "debit": "135.00", "credit": "0",
         "party": ""},
        {"account_number": "1200", "account_name": "Accounts Receivable", "debit": "0",
         "credit": "135.00", "party": "Hooli"}]
    card = {row["label"]: row["value"] for row in seen["card_rows"]}
    assert card["Customer"] == "Hooli"
    assert card["Account"] == "1195 Stripe Clearing"
    assert card["Amount received"] == "135.00 USD"
    assert card["Applied to"] == f"{inv} (135.00 of 135.00 outstanding), now paid"
    rows = {tuple(r) for r in seen["read_set"]}
    inv_row = _invoice(eng, inv)
    assert rows >= {("company", inv_row["company_id"]), ("party", hooli),
                    ("account", clearing), ("account", receivable), ("sales_invoice", inv_row["id"])}
    assert any(r[0] == "fiscal_period" for r in rows)
    _, posted = _collect(eng, owner, monkeypatch, [item])
    made = posted["data"]["payments"][0]
    assert made["number"].startswith("PAY-2026-")
    assert (made["allocations"], made["unallocated"]) == ([{"number": inv, "amount": "135.00"}], "0.00")
    assert posted["ledger"][0]["voucher_type"] == "sales_payment"
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"])
            for ln in posted["ledger"][0]["lines"]] == [
        ("1195", "debit", "135.00", None), ("1200", "credit", "135.00", "Hooli")]
    assert _account(eng, "1195")["account_type"] == CLEARING_TYPE
    assert (_invoice(eng, inv)["status"], _invoice(eng, inv)["outstanding"]) == ("paid", Decimal("0.00"))
    pay = _payment(eng, made["number"])
    assert (pay["method"], pay["reference"], pay["operation_key"]) == ("card", "pi-100", None)
    assert _posting_lines(eng, "sales_payment", pay["id"]) == [
        ("1195", "debit", Decimal("135.00"), None), ("1200", "credit", Decimal("135.00"), "Hooli")]
    audit = _audit_rows(eng, "make_customer_payment", pay["id"])
    assert len(audit) == 1
    assert json.loads(audit[0]["detail"]) == {"number": made["number"], "calling_plugin": CALLER}


def test_oldest_first_applies_oldest_and_leaves_credit(caller, monkeypatch):
    eng, owner = caller
    first = _invoice_for(eng, owner, monkeypatch, "Hooli",
                         [{"item": "Support", "quantity": "2"}], "2026-11-01")
    second = _invoice_for(eng, owner, monkeypatch, "Hooli",
                          [{"item": "Support", "quantity": "3"}], "2026-11-05")
    hooli, bank = _party_id(eng, "Hooli"), _account_id(eng, "1100")
    _, posted = _collect(eng, owner, monkeypatch,
                         [_item(hooli, "150.00", bank, "oldest_first", reference="line-9")])
    made = posted["data"]["payments"][0]
    assert made["allocations"] == [{"number": first, "amount": "90.00"},
                                   {"number": second, "amount": "60.00"}]
    assert made["unallocated"] == "0.00"
    assert (_invoice(eng, first)["status"], _invoice(eng, first)["outstanding"]) == ("paid", Decimal("0.00"))
    assert (_invoice(eng, second)["status"], _invoice(eng, second)["outstanding"]) == (
        "partly_paid", Decimal("75.00"))
    _, posted = _collect(eng, owner, monkeypatch, [_item(hooli, "200.00", bank, "oldest_first")])
    rest = posted["data"]["payments"][0]
    assert rest["allocations"] == [{"number": second, "amount": "75.00"}]
    assert rest["unallocated"] == "125.00"
    assert _invoice(eng, second)["status"] == "paid"
    assert _payment(eng, rest["number"])["unallocated"] == Decimal("125.00")


def test_on_account_leaves_everything_as_credit(caller, monkeypatch):
    eng, owner = caller
    inv = _invoice_for(eng, owner, monkeypatch, "Pied Piper", [{"item": "License", "quantity": "1"}])
    piper, clearing = _party_id(eng, "Pied Piper"), _account_id(eng, "1195")
    item = _item(piper, "120.00", clearing, "on_account", method="card", reference="pi-103")
    seen = _preview(eng, "sales.preview_customer_payment", _service_input(item))
    assert (seen["allocations"], seen["unallocated"]) == ([], "120.00")
    assert [r for r in seen["read_set"] if r[0] == "sales_invoice"] == []
    card = {row["label"]: row["value"] for row in seen["card_rows"]}
    assert card["Credit left"] == "120.00 USD"
    assert "Applied to" not in card
    _, posted = _collect(eng, owner, monkeypatch, [item])
    made = posted["data"]["payments"][0]
    assert (made["allocations"], made["unallocated"]) == ([], "120.00")
    assert [(ln["account"], ln["side"], ln["amount"], ln["party"])
            for ln in posted["ledger"][0]["lines"]] == [
        ("1195", "debit", "120.00", None), ("1200", "credit", "120.00", "Pied Piper")]
    assert (_invoice(eng, inv)["status"], _invoice(eng, inv)["outstanding"]) == (
        "submitted", Decimal("120.00"))


def test_named_cancelled_invoice_refuses_not_open(caller, monkeypatch):
    eng, owner = caller
    inv = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "3"}])
    from sales_service_books import _play

    _play(eng, owner, "cancel_invoice", {"invoice": inv}, monkeypatch)
    hooli, clearing = _party_id(eng, "Hooli"), _account_id(eng, "1195")
    item = _item(hooli, "135.00", clearing, "invoice", invoice=inv)
    refused = _refuse(eng, owner, "caller_collect", {"items": [item]})
    assert (refused["code"], refused["text"]) == ("invoice_not_open", f"{inv} is cancelled.")
    with pytest.raises(Refusal) as exc:
        _preview(eng, "sales.preview_customer_payment", _service_input(item))
    assert (exc.value.code, exc.value.message) == ("invoice_not_open", f"{inv} is cancelled.")


def test_expense_group_and_frozen_accounts_refuse(caller, monkeypatch):
    eng, owner = caller
    inv = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "3"}])
    hooli = _party_id(eng, "Hooli")
    base = {"customer_id": hooli, "amount": "135.00", "currency": "USD", "date": "2026-11-15",
            "mode": "invoice", "invoice": inv}

    def attempt(number):
        return _preview(eng, "sales.preview_customer_payment",
                        _service_input({**base, "account_id": _account_id(eng, number)}))

    with pytest.raises(Refusal) as exc:
        attempt("6300")
    assert (exc.value.code, exc.value.message) == (
        "account_not_bank", "6300 Office Supplies is not a bank or clearing account.")
    refused = _refuse(eng, owner, "caller_collect",
                      {"items": [{**base, "account_id": _account_id(eng, "6300")}]})
    assert refused["code"] == "account_not_bank"
    with pytest.raises(Refusal) as exc:
        attempt("1000")
    assert (exc.value.code, exc.value.message) == (
        "account_not_bank", "1000 Assets is not a bank or clearing account.")
    _freeze(eng, "1100")
    with pytest.raises(Refusal) as exc:
        attempt("1100")
    assert (exc.value.code, exc.value.message) == ("account_frozen", "1100 Bank is frozen.")
    with pytest.raises(Refusal) as exc:
        _preview(eng, "sales.preview_customer_payment",
                 _service_input({**base, "account_id": "00000000-0000-0000-0000-000000000000"}))
    assert exc.value.code == "account_unknown"


def test_two_payments_in_one_card(caller, monkeypatch):
    eng, owner = caller
    hooli_inv = _invoice_for(eng, owner, monkeypatch, "Hooli",
                             [{"item": "Support", "quantity": "2"}])
    piper_inv = _invoice_for(eng, owner, monkeypatch, "Pied Piper",
                             [{"item": "License", "quantity": "1"}])
    hooli, piper = _party_id(eng, "Hooli"), _party_id(eng, "Pied Piper")
    bank, clearing = _account_id(eng, "1100"), _account_id(eng, "1195")
    _, posted = _collect(eng, owner, monkeypatch, [
        _item(hooli, "90.00", bank, "invoice", invoice=hooli_inv, reference="pi-1"),
        _item(piper, "50.00", clearing, "on_account", reference="pi-2")])
    first, second = posted["data"]["payments"]
    assert first["number"] != second["number"]
    assert first["number"].startswith("PAY-2026-") and second["number"].startswith("PAY-2026-")
    assert _invoice(eng, hooli_inv)["status"] == "paid"
    assert (_invoice(eng, piper_inv)["status"], _invoice(eng, piper_inv)["outstanding"]) == (
        "submitted", Decimal("120.00"))
    assert (first["unallocated"], second["unallocated"]) == ("0.00", "50.00")
    assert len(posted["ledger"]) == 2


def test_repeat_reference_surfaces_without_refusing(caller, monkeypatch):
    eng, owner = caller
    first_inv = _invoice_for(eng, owner, monkeypatch, "Hooli",
                             [{"item": "Support", "quantity": "3"}])
    hooli, clearing = _party_id(eng, "Hooli"), _account_id(eng, "1195")
    _, posted = _collect(eng, owner, monkeypatch, [
        _item(hooli, "135.00", clearing, "invoice", invoice=first_inv, reference="pi-dup")])
    first = posted["data"]["payments"][0]["number"]
    second_inv = _invoice_for(eng, owner, monkeypatch, "Hooli",
                              [{"item": "Support", "quantity": "3"}], "2026-11-11")
    item = _item(hooli, "135.00", clearing, "invoice", invoice=second_inv, reference="pi-dup")
    seen = _preview(eng, "sales.preview_customer_payment", _service_input(item))
    assert seen["possible_repeats"] == [first]
    _, posted = _collect(eng, owner, monkeypatch, [item])
    assert posted["data"]["payments"][0]["allocations"] == [{"number": second_inv, "amount": "135.00"}]
    assert _invoice(eng, second_inv)["status"] == "paid"


def test_mode_and_invoice_must_agree(caller, monkeypatch):
    eng, owner = caller
    inv = _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "3"}])
    hooli, clearing = _party_id(eng, "Hooli"), _account_id(eng, "1195")
    with pytest.raises(Refusal) as exc:
        _preview(eng, "sales.preview_customer_payment", _service_input(
            _item(hooli, "135.00", clearing, "on_account", invoice=inv)))
    assert exc.value.code == "service_input"
    item = _item(hooli, "135.00", clearing, "invoice")
    with pytest.raises(Refusal) as exc:
        _preview(eng, "sales.preview_customer_payment", _service_input(item))
    assert exc.value.code == "service_input"


def test_card_rows_are_the_record_cards_rows(caller, monkeypatch):
    eng, owner = caller
    _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "2"}], "2026-11-01")
    _invoice_for(eng, owner, monkeypatch, "Hooli", [{"item": "Support", "quantity": "3"}], "2026-11-05")
    hooli, bank = _party_id(eng, "Hooli"), _account_id(eng, "1100")
    item = _item(hooli, "250.00", bank, "oldest_first", method="transfer", reference="line-9")
    seen = _preview(eng, "sales.preview_customer_payment", _service_input(item))
    card = door.act(eng, "record_payment",
                    {"customer": "Hooli", "amount": "250.00", "oldest_first": True, "date": "2026-11-15",
                     "account": "1100", "method": "transfer", "reference": "line-9"}, owner)
    assert card["kind"] == "card", card
    company, *rows = [(row["label"], row["value"]) for row in card["rows"]]
    assert company == ("Company", "Acme Services")  # the door's own first row, on every card
    assert [(row["label"], row["value"]) for row in seen["card_rows"]] == rows
    assert [row["label"] for row in seen["card_rows"]].count("Applied to") == 2
    assert dict((row["label"], row["value"]) for row in seen["card_rows"])["Credit left"] == "25.00 USD"
