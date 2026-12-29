"""A credit above what its bill owes: the named bill first (held or not), then the supplier's other open bills
oldest first with held ones left out, and the rest stays open until the supplier's next bills take it first.

The story: 10 boards received and billed at 30.00 (BILL-2026-00001, 300.00); a payment of 280.00 leaves 20.00 on
it; a plain bill of 25.00 (BILL-2026-00002). 2 boards go back and Elm credits them (60.00): 20.00 to the first
bill, 25.00 to the second, 15.00 left. A draft of 10.00 submitted later takes 10.00 of it, and a bill of 40.00
takes the last 5.00, leaving 35.00 owed.
"""
from __future__ import annotations

from decimal import Decimal

from credit_books import BOARD, ELM, ledger_lines, received_and_billed, rows, shop  # noqa: F401

CREDIT = "PCN-2026-00001"


def _owing_two(shop) -> tuple[str, str, str]:
    """The first bill with 20.00 left after a payment, and a plain second bill of 25.00."""
    _order, receipt, first = received_and_billed(shop)
    shop.post("pay_supplier", {"supplier": ELM, "amount": "280.00", "pay_from": "Bank"})
    second = shop.bill({"supplier": ELM, "lines": [{"account": "Electricity", "amount": "25.00"}]})
    return receipt, first, second


def _credit_two(shop, first: str) -> dict:
    return shop.card("record_supplier_credit", {"bill": first, "lines": [{"item": BOARD, "quantity": "2"}]})


def test_a_credit_above_its_bill_spreads_oldest_first_and_leaves_a_rest(shop):
    receipt, first, second = _owing_two(shop)
    shop.send_back(receipt, "2")
    card = _credit_two(shop, first)
    figures = rows(card)
    assert figures["Total credit"] == ["60.00"]
    assert figures[f"Applied to {first}"] == ["20.00"]
    assert figures[f"Applied to {second}"] == ["25.00"]
    assert figures["Left as credit"] == ["15.00"]
    assert figures["Outstanding after"] == ["0.00"]
    labels = [row["label"] for row in card["rows"]]
    assert labels.index(f"Applied to {first}") < labels.index(f"Applied to {second}") < labels.index(
        "Left as credit")
    posted = shop.approve(card)
    assert ledger_lines(posted) == [("2100", "debit", "60.00", ELM), ("2300", "credit", "60.00", None)]
    assert shop.allocations(CREDIT) == [(first, "20.00"), (second, "25.00")]
    assert (shop.outstanding(first), shop.item(first)["status"]) == ("0.00", "paid")
    assert (shop.outstanding(second), shop.item(second)["status"]) == ("0.00", "paid")
    # A credit is not a payment: the payment still stands alone on the first bill, and none on the second.
    assert [amount for _number, amount in shop.payments(first)] == ["280.00"]
    assert shop.payments(second) == []
    payables = shop.read("get_metric", {"metric": "payables"})
    assert payables["data"]["value"] == "-15.00"
    assert "(credit in their favour)" in payables["text"]


def test_the_next_bills_take_the_rest_first(shop):
    receipt, first, second = _owing_two(shop)
    shop.send_back(receipt, "2")
    shop.approve(_credit_two(shop, first))
    draft = shop.card("record_bill", {"supplier": ELM, "submit": False,
                                      "lines": [{"account": "Electricity", "amount": "10.00"}]})
    assert not [row for row in draft["rows"] if row["label"].startswith("Credit ")]
    third = shop.approve(draft)["data"]["number"]
    card = shop.card("submit_bill", {"bill": third})
    figures = rows(card)
    assert figures[f"Credit {CREDIT} applied"] == ["10.00"]
    assert figures["Owed to this supplier after this bill"] == ["0.00"]
    shop.approve(card)
    assert (shop.outstanding(third), shop.item(third)["status"]) == ("0.00", "paid")
    card = shop.card("record_bill", {"supplier": ELM, "lines": [{"account": "Electricity", "amount": "40.00"}]})
    figures = rows(card)
    assert figures[f"Credit {CREDIT} applied"] == ["5.00"]
    assert figures[f"Owed to {ELM} after this bill"] == ["35.00"]
    labels = [row["label"] for row in card["rows"]]
    assert labels.index(f"Credit {CREDIT} applied") + 1 == labels.index(f"Owed to {ELM} after this bill")
    posted = shop.approve(card)
    fourth = posted["data"]["number"]
    assert posted["text"].endswith(" Still owed: 35.00 USD.")
    assert ledger_lines(posted) == [("6200", "debit", "40.00", None), ("2100", "credit", "40.00", ELM)]
    assert shop.outstanding(fourth) == "35.00"
    assert shop.allocations(CREDIT) == [(first, "20.00"), (second, "25.00"), (third, "10.00"), (fourth, "5.00")]
    card = shop.card("record_bill", {"supplier": ELM, "lines": [{"account": "Electricity", "amount": "12.00"}]})
    assert not [row for row in card["rows"] if row["label"].startswith("Credit ")]
    assert rows(card)[f"Owed to {ELM} after this bill"] == ["47.00"]
    payables = shop.read("get_metric", {"metric": "payables"})
    assert payables["data"]["value"] == "35.00"


def test_a_held_named_bill_still_takes_its_credit(shop):
    _order, receipt, bill = received_and_billed(shop)
    shop.post("hold_bill", {"bill": bill})
    shop.send_back(receipt, "2")
    card = shop.card("record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": "2"}]})
    assert rows(card)[f"Applied to {bill}"] == ["60.00"]
    assert "Left as credit" not in rows(card)
    shop.approve(card)
    item = shop.item(bill)
    assert (str(item["outstanding"]), item["on_hold"]) == ("240.00", True)


def test_a_held_other_bill_is_left_out_and_the_rest_stays(shop):
    receipt, first, second = _owing_two(shop)
    shop.post("hold_bill", {"bill": second})
    shop.send_back(receipt, "2")
    card = _credit_two(shop, first)
    figures = rows(card)
    assert figures[f"Applied to {first}"] == ["20.00"]
    assert f"Applied to {second}" not in figures
    assert figures["Left as credit"] == ["40.00"]
    shop.approve(card)
    assert shop.allocations(CREDIT) == [(first, "20.00")]
    assert shop.outstanding(second) == "25.00"
    assert shop.balance("2100") == Decimal("15.00")  # a debit: the 40.00 rest less the 25.00 held
