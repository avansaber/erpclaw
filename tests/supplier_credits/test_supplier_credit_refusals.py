"""What a supplier credit refuses, and what refuses because of one: each refusal changes nothing.

A credit refuses a bill that is not submitted, a bill in another currency, a line with no item (the account and
amount form), and more units than the line billed less what is credited already. A bill that a credit names, or
whose item an allocation lowered, refuses its cancel while credits cannot be cancelled; the refusal sends the
owner to another credit only when a credit can still take back part of an item line.
"""
from __future__ import annotations

from bookdiff import changes, snapshot
from credit_books import BOARD, ELM, received_and_billed, shop  # noqa: F401


def _refused(shop, action: str, fields: dict, code: str) -> dict:
    before = snapshot(shop.eng)
    out = shop.refusal(action, fields)
    assert out["code"] == code, out
    assert changes(before, snapshot(shop.eng)) == {}
    return out


def test_more_than_billed_less_credited_is_refused_with_both_figures(shop):
    _order, receipt, bill = received_and_billed(shop)
    out = _refused(shop, "record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": "11"}]},
                   "credit_above_billed")
    assert out["text"] == (f"Line 1 of {bill} billed 10 Circuit Board and 0 are credited already, so at most 10 "
                           "can be credited, not 11.")
    shop.send_back(receipt, "2")
    shop.post("record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": "2"}]})
    out = _refused(shop, "record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": "9"}]},
                   "credit_above_billed")
    assert out["text"] == (f"Line 1 of {bill} billed 10 Circuit Board and 2 are credited already, so at most 8 "
                           "can be credited, not 9.")
    _refused(shop, "record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": "5"},
                                                                      {"bill_line": 1, "quantity": "4"}]},
             "credit_above_billed")



def test_a_bill_credited_in_full_refuses_its_cancel_without_sending_to_another_credit(shop):
    _order, receipt, bill = received_and_billed(shop)
    shop.send_back(receipt, "10")
    shop.post("record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": "10"}]})
    _refused(shop, "record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": "1"}]},
             "credit_above_billed")
    out = _refused(shop, "cancel_bill", {"bill": bill}, "bill_has_credit")
    assert out["text"] == f"{bill} has supplier credit PCN-2026-00001; it cannot be cancelled in ERPClaw yet."

def test_a_line_with_no_item_is_not_credited(shop):
    bill = shop.bill({"supplier": ELM, "lines": [{"account": "Electricity", "amount": "50.00"}]})
    text = f"Line 1 of {bill} is an account line with no item, so it cannot be credited in ERPClaw yet."
    out = _refused(shop, "record_supplier_credit", {"bill": bill, "lines": [{"bill_line": 1, "quantity": "1"}]},
                   "credit_line_no_item")
    assert out["text"] == text
    out = _refused(shop, "record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": "1"}]},
                   "credit_line_no_item")
    assert out["text"] == text


def test_a_bill_that_is_not_submitted_or_not_in_the_books_currency_is_refused(shop):
    draft = shop.post("record_bill", {"supplier": ELM, "submit": False,
                                      "lines": [{"account": "Electricity", "amount": "50.00"}]})["data"]["number"]
    _refused(shop, "record_supplier_credit", {"bill": draft, "lines": [{"bill_line": 1, "quantity": "1"}]},
             "bill_not_open")
    cancelled = shop.bill({"supplier": ELM, "lines": [{"account": "Electricity", "amount": "60.00"}]})
    shop.post("cancel_bill", {"bill": cancelled})
    out = _refused(shop, "record_supplier_credit", {"bill": cancelled, "lines": [{"bill_line": 1, "quantity": "1"}]},
                   "bill_not_open")
    assert out["text"] == f"{cancelled} is cancelled, so no credit can be recorded against it."
    foreign = shop.bill({"supplier": ELM, "lines": [{"account": "Electricity", "amount": "100.00"}],
                         "currency": "EUR", "rate": "1.1"})
    _refused(shop, "record_supplier_credit", {"bill": foreign, "lines": [{"bill_line": 1, "quantity": "1"}]},
             "credit_currency")


def test_a_bill_with_a_credit_refuses_its_cancel(shop):
    _order, receipt, first = received_and_billed(shop)
    shop.post("pay_supplier", {"supplier": ELM, "amount": "280.00", "pay_from": "Bank"})
    second = shop.bill({"supplier": ELM, "lines": [{"account": "Electricity", "amount": "25.00"}]})
    third = shop.bill({"supplier": ELM, "lines": [{"account": "Electricity", "amount": "70.00"}]})
    shop.send_back(receipt, "2")
    shop.post("record_supplier_credit", {"bill": first, "lines": [{"item": BOARD, "quantity": "2"}]})
    out = _refused(shop, "cancel_bill", {"bill": first}, "bill_has_credit")
    assert out["text"] == (f"{first} has supplier credit PCN-2026-00001; it cannot be cancelled in "
                           "ERPClaw yet. To take back more of it, record another supplier credit for its item lines.")
    out = _refused(shop, "cancel_bill", {"bill": second}, "bill_has_credit")
    assert out["text"] == (f"{second} has supplier credit PCN-2026-00001; it cannot be cancelled in "
                           "ERPClaw yet.")
    assert shop.outstanding(third) == "55.00"
    out = _refused(shop, "cancel_bill", {"bill": third}, "bill_has_credit")
    assert "PCN-2026-00001" in out["text"]
    plain = shop.bill({"supplier": ELM, "lines": [{"account": "Electricity", "amount": "9.00"}]})
    shop.post("cancel_bill", {"bill": plain})
