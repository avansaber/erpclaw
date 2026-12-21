"""A bill that a supplier credit lowered can still be paid, and the payment check stays strict.

The payment check counts every credit applied to a payable: what the bill was, less the live payments and the
credits applied to it, is what it still owes, in the bill's currency and in the books currency. A payable whose
outstanding amount changed with no payment and no credit behind it is still refused.

The story: 10 boards ordered, received and billed at 10.00 (100.00); 3 go back and Elm credits them (30.00).
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import update

from credit_books import BOARD, ELM, received_and_billed, rows, shop, values  # noqa: F401
from erpclaw_core import payables
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.plugins import REGISTRY

D = Decimal


def _credited(shop, credit: str = "3") -> str:
    """A bill of 100.00 with a credit of 3 boards (30.00) on it; the bill's number."""
    _order, receipt, bill = received_and_billed(shop, order_rate="10.00", bill_rate="10.00")
    shop.send_back(receipt, credit)
    shop.post("record_supplier_credit", {"bill": bill, "lines": [{"item": BOARD, "quantity": credit}]})
    return bill


def _pay(shop, amount: str, **more) -> dict:
    return shop.card("pay_supplier", {"supplier": ELM, "amount": amount, "pay_from": "Bank", **more})


def _plant(shop, bill: str, **values_) -> None:
    """Change the bill's own payable row by hand, as no card would."""
    item = shop.item(bill)
    with shop.eng.begin() as conn:
        conn.execute(update(supplier_payable).where(supplier_payable.c.id == item["id"]).values(**values_))


def test_a_credited_bill_is_paid_in_full(shop):
    bill = _credited(shop)
    assert shop.outstanding(bill) == "70.00"
    card = _pay(shop, "70.00")
    assert rows(card)[f"Applied to {bill}"] == ["70.00", "70.00", "0.00"]
    assert values(card)[f"Applied to {bill}"] == ["70.00 of 70.00 owed; 0.00 remains"]
    assert rows(card)["Total still owed"] == ["0.00"]
    posted = shop.approve(card)
    assert posted["text"].startswith(f"Paid {ELM} 70.00 USD, payment SPAY-2026-")
    item = shop.item(bill)
    assert (str(item["outstanding"]), str(item["functional_outstanding"]), item["status"]) == (
        "0.00", "0.00", "paid")
    assert [amount for _number, amount in shop.payments(bill)] == ["70.00"]
    assert shop.read("get_metric", {"metric": "payables"})["data"]["value"] == "0.00"


def test_an_app_that_offers_only_the_one_item_read_is_asked_item_by_item(shop, monkeypatch):
    bill = _credited(shop)
    monkeypatch.delitem(REGISTRY.services, f"purchases.{payables.CREDITS_BY_SUPPLIER}")
    card = _pay(shop, "70.00")
    assert values(card)[f"Applied to {bill}"] == ["70.00 of 70.00 owed; 0.00 remains"]
    shop.approve(card)
    assert (str(shop.item(bill)["outstanding"]), shop.item(bill)["status"]) == ("0.00", "paid")


def test_a_part_payment_after_a_credit_leaves_the_rest_owed(shop):
    bill = _credited(shop)
    card = _pay(shop, "50.00")
    assert values(card)[f"Applied to {bill}"] == ["50.00 of 70.00 owed; 20.00 remains"]
    shop.approve(card)
    item = shop.item(bill)
    assert (str(item["outstanding"]), str(item["functional_outstanding"]), item["status"]) == (
        "20.00", "20.00", "open")
    payables = shop.read("get_metric", {"metric": "payables"})
    assert payables["data"]["value"] == "20.00"
    # The rest is paid as well: the check counts the credit and the first payment together.
    card = _pay(shop, "20.00")
    assert values(card)[f"Applied to {bill}"] == ["20.00 of 20.00 owed; 0.00 remains"]
    shop.approve(card)
    item = shop.item(bill)
    assert (str(item["outstanding"]), item["status"]) == ("0.00", "paid")
    assert [amount for _number, amount in shop.payments(bill)] == ["50.00", "20.00"]


def test_a_payment_after_a_credit_can_be_reversed(shop):
    bill = _credited(shop)
    number = shop.approve(_pay(shop, "50.00"))["data"]["number"]
    card = shop.card("reverse_supplier_payment", {"payment": number})
    shop.approve(card)
    item = shop.item(bill)
    assert (str(item["outstanding"]), str(item["functional_outstanding"]), item["status"]) == (
        "70.00", "70.00", "open")
    # Paid again after the reversal, in full: the reversed payment no longer counts, the credit still does.
    shop.approve(_pay(shop, "70.00"))
    assert (shop.outstanding(bill), shop.item(bill)["status"]) == ("0.00", "paid")


def test_a_bill_that_took_a_credits_rest_is_paid(shop):
    """A credit of 30.00 on a bill that owes 20.00 leaves 10.00; the next bill of 25.00 takes it at once."""
    _order, receipt, first = received_and_billed(shop, order_rate="10.00", bill_rate="10.00")
    shop.post("pay_supplier", {"supplier": ELM, "amount": "80.00", "pay_from": "Bank"})
    shop.send_back(receipt, "3")
    shop.post("record_supplier_credit", {"bill": first, "lines": [{"item": BOARD, "quantity": "3"}]})
    assert (shop.outstanding(first), shop.item(first)["status"]) == ("0.00", "paid")
    second = shop.bill({"supplier": ELM, "lines": [{"account": "Electricity", "amount": "25.00"}]})
    assert shop.outstanding(second) == "15.00"
    card = _pay(shop, "15.00")
    assert values(card)[f"Applied to {second}"] == ["15.00 of 15.00 owed; 0.00 remains"]
    shop.approve(card)
    assert (shop.outstanding(second), shop.item(second)["status"]) == ("0.00", "paid")


def test_an_outstanding_changed_with_no_payment_or_credit_is_still_refused(shop):
    plain = shop.bill({"supplier": ELM, "lines": [{"account": "Electricity", "amount": "100.00"}]})
    _plant(shop, plain, outstanding=D("90.00"), functional_outstanding=D("90.00"))
    out = shop.refusal("pay_supplier", {"supplier": ELM, "amount": "10.00", "pay_from": "Bank"})
    assert out["code"] == "payment_source"
    assert out["text"] == "A delivery's outstanding amount does not match its stored live allocations."


def test_a_credited_bill_changed_by_hand_is_still_refused(shop):
    bill = _credited(shop)
    _plant(shop, bill, outstanding=D("60.00"), functional_outstanding=D("60.00"))
    out = shop.refusal("pay_supplier", {"supplier": ELM, "amount": "60.00", "pay_from": "Bank"})
    assert out["code"] == "payment_source"
    # Raised above what the credit left, it is refused as well.
    _plant(shop, bill, outstanding=D("80.00"), functional_outstanding=D("80.00"))
    assert shop.refusal("pay_supplier", {"supplier": ELM, "amount": "10.00", "pay_from": "Bank"})["code"] == (
        "payment_source")


def test_a_credited_bill_whose_books_side_alone_changed_is_still_refused(shop):
    bill = _credited(shop)
    _plant(shop, bill, functional_outstanding=D("60.00"))
    out = shop.refusal("pay_supplier", {"supplier": ELM, "amount": "70.00", "pay_from": "Bank"})
    assert out["code"] == "payment_source"


def test_a_foreign_bill_takes_no_credit_and_its_check_stays_strict(shop):
    """A credit is in the books currency only, so a foreign bill never carries one: the credit is refused, a
    credit on another bill leaves it as it was, it is paid in its own currency, and a hand change is refused."""
    foreign = shop.bill({"supplier": ELM, "lines": [{"account": "Electricity", "amount": "100.00"}],
                         "currency": "EUR", "rate": "1.1"})
    out = shop.refusal("record_supplier_credit", {"bill": foreign, "lines": [{"bill_line": 1, "quantity": "1"}]})
    assert out["code"] == "credit_currency"
    home = _credited(shop)
    assert shop.outstanding(home) == "70.00"
    assert (str(shop.item(foreign)["outstanding"]), str(shop.item(foreign)["functional_outstanding"])) == (
        "100.00", "110.00")
    _plant(shop, foreign, functional_outstanding=D("100.00"))
    out = shop.refusal("pay_supplier", {"supplier": ELM, "amount": "40.00", "pay_from": "Bank",
                                        "currency": "EUR", "rate": "1.1"})
    assert out["code"] == "payment_source"
    _plant(shop, foreign, functional_outstanding=D("110.00"))
    shop.post("pay_supplier", {"supplier": ELM, "amount": "40.00", "pay_from": "Bank", "currency": "EUR",
                               "rate": "1.1"})
    item = shop.item(foreign)
    assert (str(item["outstanding"]), str(item["functional_outstanding"])) == ("60.00", "66.00")
    shop.post("pay_supplier", {"supplier": ELM, "amount": "70.00", "pay_from": "Bank", "currency": "USD"})
    assert (shop.outstanding(home), shop.item(home)["status"]) == ("0.00", "paid")


def test_a_credited_bill_that_a_named_payment_leaves_alone_is_counted_and_checked(shop):
    bill = _credited(shop)
    plain = shop.bill({"supplier": ELM, "lines": [{"account": "Electricity", "amount": "100.00"}]})
    card = _pay(shop, "40.00", bills=[plain])
    assert values(card)[f"Applied to {plain}"] == ["40.00 of 100.00 owed; 60.00 remains"]
    assert rows(card)["Total still owed"] == ["130.00"]
    _plant(shop, bill, outstanding=D("80.00"), functional_outstanding=D("80.00"))
    out = shop.refusal("pay_supplier", {"supplier": ELM, "amount": "40.00", "pay_from": "Bank", "bills": [plain]})
    assert out["code"] == "payment_source"
