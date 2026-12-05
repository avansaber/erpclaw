"""The two worked credits: a return after a bill at the order price (all of the credit back to 2300), and a return
after a bill above the order price (the credit splits into the cleared share and the line's own price gap).

Every expected figure is worked by hand from the story: 10 boards at 30.00 received (300.00), billed at 30.00 or
33.00, 2 sent back at the receipt rate (60.00), then credited by quantity at the bill rate.
"""
from __future__ import annotations

from decimal import Decimal

from credit_books import BOARD, ELM, TODAY, ledger_lines, received_and_billed, rows, shop, values  # noqa: F401


def test_a_credit_after_a_bill_at_the_order_price_goes_back_to_2300(shop):
    order, receipt, bill = received_and_billed(shop)
    shop.send_back(receipt, "2")
    card = shop.card("record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": "2"}]})
    assert card["title"] == "Record a supplier credit"
    figures = rows(card)
    assert figures["Bill"] == ["300.00"]
    assert figures["Credit"] == ["30.00", "60.00"]
    assert values(card)["Credit"] == ["2 x Circuit Board @ 30.00 = 60.00"]
    assert figures["Total credit"] == ["60.00"]
    assert figures[f"Applied to {bill}"] == ["60.00"]
    assert figures["Outstanding after"] == ["240.00"]
    assert "Left as credit" not in figures
    assert [b["amount"] for b in card["books"]] == ["60.00", "60.00"]
    assert card["filled_in"][0]["field"] == "date" and card["filled_in"][0]["value"] == TODAY
    posted = shop.approve(card)
    assert posted["data"] == {"number": "PCN-2026-00001", "total": "60.00"}
    assert ledger_lines(posted) == [("2100", "debit", "60.00", ELM), ("2300", "credit", "60.00", None)]
    assert shop.balance("2300") == Decimal("0.00")
    assert shop.outstanding(bill) == "240.00"
    assert shop.credit_lines("PCN-2026-00001") == [("2", "60.00", "60.00")]
    assert shop.allocations("PCN-2026-00001") == [(bill, "60.00")]
    payables = shop.read("get_metric", {"metric": "payables"})
    assert payables["data"]["value"] == "240.00"
    assert payables["data"]["rows"] == [{"name": ELM, "value": "240.00"}]
    assert shop.order_status(order) == "partly_received"


def test_a_credit_after_a_bill_above_the_order_price_reverses_the_lines_own_gap(shop):
    order, receipt, bill = received_and_billed(shop, bill_rate="33.00")
    assert shop.balance("2300") == Decimal("0.00") and shop.balance("5220") == Decimal("30.00")
    shop.send_back(receipt, "2")
    assert shop.balance("2300") == Decimal("60.00")
    card = shop.card("record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": "2"}]})
    figures = rows(card)
    assert figures["Bill"] == ["330.00"]
    assert figures["Credit"] == ["33.00", "66.00"]
    assert values(card)["Credit"] == ["2 x Circuit Board @ 33.00 = 66.00"]
    assert figures["Total credit"] == ["66.00"]
    assert figures[f"Applied to {bill}"] == ["66.00"]
    assert figures["Outstanding after"] == ["264.00"]
    assert [b["amount"] for b in card["books"]] == ["66.00", "60.00", "6.00"]
    posted = shop.approve(card)
    assert posted["data"] == {"number": "PCN-2026-00001", "total": "66.00"}
    assert ledger_lines(posted) == [("2100", "debit", "66.00", ELM), ("2300", "credit", "60.00", None),
                                    ("5220", "credit", "6.00", None)]
    assert shop.balance("2300") == Decimal("0.00")
    assert shop.balance("5220") == Decimal("24.00")
    assert shop.outstanding(bill) == "264.00"
    assert shop.credit_lines("PCN-2026-00001") == [("2", "66.00", "60.00")]
    assert shop.order_status(order) == "partly_received"
    balances = shop.read("get_report", {"report": "account_balances", "account": "2300"})
    assert balances["data"]["rows"] == []
