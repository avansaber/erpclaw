"""A line credited in parts adds up to the line's own posting exactly, and a covered service line's credit goes
back to its expense account.

The parts: 3 boards ordered and received at 30.00 (90.00), billed at 33.3333 (100.00: 2300 90.00, 5220 10.00).
One unit credited first takes a third of each, rounded (33.33 = 30.00 + 3.33); the last two take the rest
(66.67 = 60.00 + 6.67), so the three units reverse 100.00, 90.00 and 10.00 exactly.
"""
from __future__ import annotations

from decimal import Decimal

from credit_books import (BOARD, CITY, ELM, FREIGHT, ledger_lines, received_and_billed, rows,  # noqa: F401
                          shop, values)


def test_a_line_credited_in_two_parts_reverses_its_posting_exactly(shop):
    order, receipt, bill = received_and_billed(shop, quantity="3", bill_rate="33.3333", tolerance="12")
    assert shop.balance("5220") == Decimal("10.00")
    shop.send_back(receipt, "1")
    card = shop.card("record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": "1"}]})
    assert values(card)["Credit"] == ["1 x Circuit Board @ 33.3333 = 33.33"]
    assert [b["amount"] for b in card["books"]] == ["33.33", "30.00", "3.33"]
    first = shop.approve(card)
    assert ledger_lines(first) == [("2100", "debit", "33.33", ELM), ("2300", "credit", "30.00", None),
                                   ("5220", "credit", "3.33", None)]
    shop.send_back(receipt, "2")
    card = shop.card("record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": "2"}]})
    assert rows(card)["Credit"] == ["33.3333", "66.67"]
    assert rows(card)["Outstanding after"] == ["0.00"]
    second = shop.approve(card)
    assert second["data"] == {"number": "PCN-2026-00002", "total": "66.67"}
    assert ledger_lines(second) == [("2100", "debit", "66.67", ELM), ("2300", "credit", "60.00", None),
                                    ("5220", "credit", "6.67", None)]
    assert shop.credit_lines("PCN-2026-00001") == [("1", "33.33", "30.00")]
    assert shop.credit_lines("PCN-2026-00002") == [("2", "66.67", "60.00")]
    assert shop.balance("2300") == Decimal("0.00")
    assert shop.balance("5220") == Decimal("0.00")
    assert shop.outstanding(bill) == "0.00"
    assert shop.item(bill)["status"] == "paid"
    assert shop.order_status(order) == "submitted"


def test_two_lines_of_one_credit_on_one_bill_line_count_up_together(shop):
    _order, receipt, bill = received_and_billed(shop, quantity="3", bill_rate="33.3333", tolerance="12")
    shop.send_back(receipt, "3")
    posted = shop.post("record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": "1"},
                                                                          {"bill_line": 1, "quantity": "2"}]})
    assert posted["data"]["total"] == "100.00"
    assert shop.credit_lines("PCN-2026-00001") == [("1", "33.33", "30.00"), ("2", "66.67", "60.00")]
    assert ledger_lines(posted) == [("2100", "debit", "100.00", ELM), ("2300", "credit", "90.00", None),
                                    ("5220", "credit", "10.00", None)]


def test_a_covered_service_line_credits_its_expense_account(shop):
    order = shop.order(CITY, [{"item": FREIGHT, "quantity": "2", "rate": "60.00", "account": "Electricity"}])
    bill = shop.bill({"supplier": CITY, "lines": [{"item": FREIGHT, "quantity": "2", "order": order}]})
    assert shop.order_status(order) == "closed"
    card = shop.card("record_supplier_credit", {"bill": bill, "lines": [{"item": FREIGHT, "quantity": "1"}]})
    assert values(card)["Credit"] == ["1 x Freight @ 60.00 = 60.00"]
    assert [b["amount"] for b in card["books"]] == ["60.00", "60.00"]
    assert rows(card)["Outstanding after"] == ["60.00"]
    posted = shop.approve(card)
    assert ledger_lines(posted) == [("2100", "debit", "60.00", CITY), ("6200", "credit", "60.00", None)]
    assert shop.credit_lines("PCN-2026-00001") == [("1", "60.00", None)]
    assert shop.balance("2300") == Decimal("0.00") and shop.balance("5220") == Decimal("0.00")
    assert shop.order_status(order) == "partly_billed"
