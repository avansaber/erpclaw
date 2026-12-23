"""Goods come in at the order's price less the tax inside it, and the bill claims that tax.

The demo books with a 10% purchase tax included in the price and a stock item, as in test_goods_included_tax.
Each history ends with the received not billed account, price variance and the stock value read from the books.
An old receipt (one from before the tax was left out) is made by receiving with the receipt's taxes not known.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_purchases import order_tables as ot
from erpclaw_purchases import tables as t
from erpclaw_purchases import receipt_value
from erpclaw_stock import service as stock_service
from erpclaw_core.common import Refusal

from test_credit_on_taxed_bill import Books as CreditBooks, tax_account
from test_goods_included_tax import (INPUT, RECEIVED, ROD, SUPPLIER, VARIANCE, Books, _filled,  # noqa: F401
                                     _not_filled, _rows, us_books)


@pytest.fixture
def books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    made = Books(engine)
    made.set_up()
    return made


def _ends(books) -> tuple:
    """(received not billed, price variance, stock value)."""
    return books.balance(RECEIVED), books.balance(VARIANCE), books.on_hand()[1]


def _old_receipt(books, monkeypatch, number, quantity):
    """A receipt as the books made it before the tax was left out: the full price, nothing kept as left out."""
    with monkeypatch.context() as patch:
        patch.setattr(receipt_value, "terms", lambda ctx, line: receipt_value.Terms(None))
        books.receive(number, quantity)


def _left_out(books) -> list:
    with books.engine.connect() as conn:
        rows = conn.execute(select(ot.purchase_receipt_line.c.amount, ot.purchase_receipt_line.c.tax_left_out)
                            .order_by(ot.purchase_receipt_line.c.receipt_id)).all()
    return [(str(a), None if b is None else str(b)) for a, b in rows]


def test_goods_come_in_without_the_tax_and_the_bill_claims_it_then_return_cancel_and_bill_again(books):
    number = books.order("10", "INCL10")
    receipt = books.card("receive_purchase_order", order=number, lines=[{"line": 1, "received": "10"}])
    assert _rows(receipt)[ROD] == "10 accepted at 11.00, less 10.00 tax in the price (INCL10) = 100.00"
    books.approve(receipt)
    assert _left_out(books) == [("100.00", "10.00")]

    card = books.bill(number)

    assert card["warnings"] == ["The price includes INCL10. The goods came in without it, so this bill claims 10.00."]
    assert _ends(books) == (0, 0, Decimal("100.00"))
    assert books.balance(INPUT) == Decimal("10.00")

    books.play("return_to_supplier", receipt="PRN-2026-00001", lines=[{"line": 1, "quantity": "4"}])
    books.play("cancel_bill", bill="BILL-2026-00001")
    books.bill(number, "6")

    assert _ends(books) == (0, 0, Decimal("60.00"))
    assert books.balance(INPUT) == Decimal("6.00")


def test_units_billed_first_without_the_tax_come_in_without_it_and_a_bill_made_again_with_it_repairs(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10", "INCL10")
    books.bill(number, taxes=[])

    receipt = books.card("receive_purchase_order", order=number, lines=[{"line": 1, "received": "10"}])

    rows = _rows(receipt)
    assert rows[ROD] == "10 accepted at 11.00, less 10.00 tax in the price (INCL10) = 100.00"
    assert rows["Billed first"] == (
        "These 10 were billed before without their tax (10.00). They come in at 100.00, and 10.00 goes to Purchase "
        "Price Variance as a cost. If the supplier's bill shows the tax, cancel that bill and record it again with "
        "the tax.")
    books.approve(receipt)
    assert _ends(books) == (0, Decimal("10.00"), Decimal("100.00"))

    books.play("cancel_bill", bill="BILL-2026-00001")
    card = books.bill(number)

    assert _filled(card)["lines.0.taxes"] == "INCL10"
    assert _ends(books) == (0, 0, Decimal("100.00"))
    assert books.balance(INPUT) == Decimal("10.00")


def test_one_unit_billed_with_the_tax_and_one_without_then_both_received(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("2", "INCL10")
    books.bill(number, "1")
    books.bill(number, "1", taxes=[])

    books.receive(number, "2")

    assert _ends(books) == (0, Decimal("1.00"), Decimal("20.00"))


def test_ten_bills_of_one_before_a_receipt_of_ten_put_its_whole_value_in_stock(books):
    books.play("set_match_tolerances", bill_needs_receipt=False, price_percent="1")
    books.play("add_item", name="Fine Wire", price="3.3333", unit="each", kind="stock", valuation_method="fifo")
    number = books.play("create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                        lines=[{"item": "Fine Wire", "quantity": "10", "rate": "3.3333"}])["data"]["number"]
    for _ in range(10):
        books.play("record_bill", supplier=SUPPLIER, lines=[{"item": "Fine Wire", "quantity": "1", "order": number}])

    books.play("receive_purchase_order", order=number, lines=[{"line": 1, "received": "10"}])

    assert books.balance(RECEIVED) == 0
    assert _left_out(books) == [("33.33", "0.00")]
    assert books.balance(VARIANCE) == Decimal("-0.03")


def test_a_bill_made_first_with_the_tax_taken_off_the_order_after_comes_in_at_the_untaxed_price(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10", "INCL10")
    books.bill(number)
    books.play("change_purchase_order", order=number, lines=[{"line": 1, "taxes": []}])

    books.receive(number)

    assert _ends(books) == (0, 0, Decimal("100.00"))


@pytest.mark.parametrize("taxes, variance", [(None, "0"), (["INCL10"], "-10.00")], ids=["default", "claimed"])
def test_an_old_receipt_keeps_the_full_price_and_the_present_question(books, monkeypatch, taxes, variance):
    number = books.order("10", "INCL10")
    _old_receipt(books, monkeypatch, number, "10")
    assert _left_out(books) == [("110.00", None)]

    more = {} if taxes is None else {"taxes": taxes}
    card = books.bill(number, **more)

    if taxes is None:
        assert "is not filled in" in card["warnings"][0]
    assert _ends(books) == (0, Decimal(variance), Decimal("110.00"))


@pytest.mark.parametrize("named, cleared", [("PRN-2026-00001", "55.00"), ("PRN-2026-00002", "50.00")],
                         ids=["old", "new"])
def test_a_part_bill_on_an_old_and_a_new_receipt_clears_the_receipt_it_names(books, monkeypatch, named, cleared):
    number = books.order("10", "INCL10")
    _old_receipt(books, monkeypatch, number, "5")
    books.receive(number, "5")

    books.bill(number, "5", receipt=named, taxes=["INCL10"] if named.endswith("2") else [])

    with books.engine.connect() as conn:
        got = conn.execute(select(t.purchase_bill_line.c.cleared)).scalar_one()
    assert str(got) == cleared
    assert books.balance(RECEIVED) == Decimal("-105.00") + Decimal(cleared)
    assert books.balance(VARIANCE) == 0


def test_one_bill_of_two_lines_over_an_old_and_a_new_receipt_picks_the_new_one_for_its_second_line(books,
                                                                                                    monkeypatch):
    number = books.order("10", "INCL10")
    _old_receipt(books, monkeypatch, number, "5")
    books.receive(number, "5")

    card = books.card("record_bill", supplier=SUPPLIER, lines=[{"item": ROD, "quantity": "5", "order": number},
                                                                {"item": ROD, "quantity": "5", "order": number}])
    books.approve(card)

    filled = _filled(card)
    assert (filled["lines.0.receipt"], filled["lines.1.receipt"]) == ("PRN-2026-00001", "PRN-2026-00002")
    assert "lines.0.taxes" not in filled and filled["lines.1.taxes"] == "INCL10"
    assert books.balance(INPUT) == Decimal("5.00")
    assert _ends(books) == (0, 0, Decimal("105.00"))


def test_after_one_bill_over_two_old_receipts_the_next_bill_picks_the_new_one_and_claims_the_tax(books,
                                                                                                   monkeypatch):
    number = books.order("15", "INCL10")
    _old_receipt(books, monkeypatch, number, "5")
    _old_receipt(books, monkeypatch, number, "5")
    books.receive(number, "5")

    books.bill(number, "10")
    card = books.bill(number, "5")

    assert _filled(card)["lines.0.receipt"] == "PRN-2026-00003"
    assert _filled(card)["lines.0.taxes"] == "INCL10"
    assert _ends(books) == (0, 0, Decimal("160.00"))


def test_another_tax_is_told_on_the_day_of_the_receipt(books, monkeypatch):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10", "INCL10")
    books.play("change_tax_rate", tax="INCL10", rate="20", start="2026-11-20")
    books.play("change_tax_rate", tax="INCL10", rate="10", start="2026-11-25")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-26")
    books.play("record_bill", supplier=SUPPLIER, date="2026-11-22",
               lines=[{"item": ROD, "quantity": "10", "order": number}])

    books.play("receive_purchase_order", order=number, date="2026-11-26", lines=[{"line": 1, "received": "10"}])

    assert _ends(books) == (0, 0, Decimal("91.67"))


def test_a_bill_that_claimed_too_much_tax_says_so_on_its_cancel_card_and_the_way_out(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10")
    books.bill(number, taxes=["INCL10"])
    receipt = books.card("receive_purchase_order", order=number, lines=[{"line": 1, "received": "10"}])
    assert _rows(receipt)[ROD] == "10 accepted at 11.00, less 10.00 tax in the price = 100.00"
    books.approve(receipt)
    assert _ends(books) == (0, 0, Decimal("100.00"))

    card = books.card("cancel_bill", bill="BILL-2026-00001")

    assert ("The goods came in at 100.00 because this bill claimed 10.00 of tax. If the next bill does not claim "
            "it, cancel the receipt and receive again before you bill.") in card["warnings"]
    books.approve(card)
    books.play("cancel_purchase_receipt", receipt="PRN-2026-00001")
    books.receive(number)
    books.bill(number)

    assert _ends(books) == (0, 0, Decimal("110.00"))


def test_the_cancel_card_of_one_of_two_bills_that_claimed_too_much_tax_names_only_its_own_units(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10")
    books.bill(number, "5", taxes=["INCL10"])
    books.bill(number, "5", taxes=["INCL10"])
    books.receive(number)

    card = books.card("cancel_bill", bill="BILL-2026-00001")

    assert [w for w in card["warnings"] if w.startswith("The goods came in at")] == [
        "The goods came in at 50.00 because this bill claimed 5.00 of tax. If the next bill does not claim it, "
        "cancel the receipt and receive again before you bill."]


def test_a_bill_that_claimed_too_much_tax_and_is_billed_again_without_it_leaves_that_tax_as_a_loss(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10")
    books.bill(number, taxes=["INCL10"])
    books.receive(number)
    books.play("cancel_bill", bill="BILL-2026-00001")

    card = books.bill(number)

    assert card["warnings"] == [NOT_CLAIMED.format(gap="10.00")]
    assert _ends(books) == (0, Decimal("10.00"), Decimal("100.00"))


@pytest.mark.parametrize("way_on", ["app-on-again", "no-tax"])
def test_a_bill_on_an_order_with_no_tax_whose_receipt_left_a_tax_out_is_refused_while_the_tax_app_is_off(books,
                                                                                                         way_on):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10")
    books.bill(number, taxes=["INCL10"])
    books.receive(number)
    books.play("cancel_bill", bill="BILL-2026-00001")
    books.play("switch_off_plugin", plugin="tax")

    out = door.act(books.engine, "record_bill", {"supplier": SUPPLIER, "lines": [
        {"item": ROD, "quantity": "10", "order": number}]}, books.owner)

    assert out["kind"] != "card", out
    assert out["code"] == "order_tax_app_off", out
    assert (f"{number} line 1 has the tax INCL10, and the Tax app is switched off. Switch the Tax app on, or say "
            "the line has no tax.") in out["text"]
    if way_on == "app-on-again":
        books.play("switch_on_plugin", plugin="tax")
        card = books.bill(number)
    else:
        card = books.bill(number, taxes=[])
    assert card["warnings"] == [NOT_CLAIMED.format(gap="10.00")]
    assert _ends(books) == (0, Decimal("10.00"), Decimal("100.00"))
    assert books.balance(INPUT) == 0


NOT_CLAIMED = ("The goods came in without the tax in their price ({gap}). This bill does not claim it, so {gap} goes "
               "to Purchase Price Variance as a cost.")


@pytest.mark.parametrize("app", ["on", "off"])
def test_a_bill_line_over_two_receipts_that_left_the_tax_out_names_the_tax_of_both(books, app):
    number = books.order("10", "INCL10")
    books.receive(number, "5")
    books.receive(number, "5")
    assert _left_out(books) == [("50.00", "5.00"), ("50.00", "5.00")]
    if app == "off":
        books.play("switch_off_plugin", plugin="tax")

    card = books.bill(number, taxes=[])

    assert card["warnings"] == [NOT_CLAIMED.format(gap="10.00")]
    assert _ends(books) == (0, Decimal("10.00"), Decimal("100.00"))


def test_a_bill_line_over_two_receipts_whose_tax_went_up_names_the_true_difference(books, monkeypatch):
    books.play("add_tax_rate", name="RED", kind="purchase", rate="5", price_included=True)
    number = books.order("10", "RED")
    books.receive(number, "5")
    books.receive(number, "5")
    books.play("change_tax_rate", tax="RED", rate="10", start="2026-11-20")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")

    card = books.bill(number)

    assert card["warnings"] == [
        "The price includes RED. The goods came in without 5.24 of tax, and this bill claims 10.00 by the rate of "
        "its day, so the 4.76 between them shows as a price difference."]
    assert _ends(books) == (0, -Decimal("4.76"), Decimal("104.76"))


def test_units_billed_first_with_a_lower_tax_say_how_much_less_on_the_receipt_card(books):
    books.play("add_tax_rate", name="INCL5", kind="purchase", rate="5", price_included=True)
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10", "INCL10")
    books.bill(number, taxes=["INCL5"])

    receipt = books.card("receive_purchase_order", order=number, lines=[{"line": 1, "received": "10"}])

    assert _rows(receipt)["Billed first"] == (
        "These 10 were billed before with 4.76 less tax than their price holds. They come in at 100.00, and 4.76 "
        "goes to Purchase Price Variance as a cost. If the supplier's bill shows the tax, cancel that bill and "
        "record it again with the tax.")
    books.approve(receipt)
    assert _ends(books) == (0, Decimal("4.76"), Decimal("100.00"))


def test_a_credit_after_goods_came_in_without_the_tax(books):
    number = books.order("10", "INCL10")
    books.receive(number)
    books.bill(number)
    books.play("return_to_supplier", receipt="PRN-2026-00001", lines=[{"line": 1, "quantity": "2"}])

    books.play("record_supplier_credit", bill="BILL-2026-00001", lines=[{"item": ROD, "quantity": "2"}])

    assert _ends(books) == (0, 0, Decimal("80.00"))
    assert books.balance(INPUT) == Decimal("8.00")


@pytest.fixture
def credit_books(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    made = CreditBooks(engine)
    made.set_up()
    return made


def test_two_taxes_in_one_price_credit_return_then_receive_and_bill_again(credit_books):
    """7 x 1.43 with 10% and 5% in the price: bill 7, credit 1, credit 2, return 3, receive 3 new, bill 3."""
    books = credit_books
    books.tax("INCL10", "10", included=True)
    books.tax("INCL5", "5", included=True)
    number = books.order("7", "1.43", "INCL10", "INCL5")
    books.receive(number, "7")
    bill = books.bill(number, "7", "INCL10", "INCL5")
    books.credit(bill, "1")
    books.credit(bill, "2")
    books.give_back("3")

    books.receive(number, "3")
    books.bill(number, "3", "INCL10", "INCL5")

    assert books.balance(RECEIVED) == 0
    assert books.balance(VARIANCE) == 0
    assert books.on_hand() == (Decimal("7"), Decimal("8.70"))
    assert books.balance(tax_account("INCL10")) + books.balance(tax_account("INCL5")) == Decimal("1.31")
    assert books.supplier() == Decimal("10.01")


def test_us_books_keep_the_full_price_in_stock(us_books):
    number = us_books.order("10", "INCL10")
    us_books.receive(number)

    assert us_books.on_hand() == (Decimal("10"), Decimal("110.00"))
    assert _left_out(us_books) == [("110.00", None)]


@pytest.mark.parametrize("said", ["0", "0.00", "110.01", "-1", "10.001", "x"])
def test_stock_refuses_a_stated_value_above_quantity_times_rate_or_not_above_zero(said):
    with pytest.raises(Refusal) as refused:
        stock_service._stated_value(said, Decimal("110.00"), "USD", 1)
    assert refused.value.code == "bad_value"


def test_stock_takes_a_stated_value_up_to_quantity_times_rate():
    assert stock_service._stated_value("100.00", Decimal("110.00"), "USD", 1) == Decimal("100.00")
    assert stock_service._stated_value("110.00", Decimal("110.00"), "USD", 1) == Decimal("110.00")


def test_the_receipt_read_shows_the_tax_left_out(books):
    number = books.order("10", "INCL10")
    books.receive(number)

    out = door.act(books.engine, "get_goods_receipt", {"receipt": "PRN-2026-00001"}, books.owner)

    assert out["data"]["lines"][0]["tax_left_out"] == "10.00"
    assert "rate 10.00, value 100.00 USD (10.00 tax in the price left out)" in out["text"]
    assert "less" not in out["text"]


def test_a_receipt_of_serial_numbers_comes_in_without_the_tax(books):
    books.play("add_item", name="Pump", price="11.00", unit="each", kind="stock", valuation_method="fifo",
               serial_tracked=True)
    number = books.play("create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                        lines=[{"item": "Pump", "quantity": "4", "rate": "11.00", "taxes": ["INCL10"]}])["data"]["number"]

    books.play("receive_purchase_order", order=number,
               lines=[{"line": 1, "received": "4", "first_serial": "SN-001", "serial_count": "4"}])
    books.play("record_bill", supplier=SUPPLIER, lines=[{"item": "Pump", "quantity": "4", "order": number}])

    assert _left_out(books) == [("40.00", "4.00")]
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0
    assert books.balance(INPUT) == Decimal("4.00")


def test_a_receipt_said_in_boxes_comes_in_without_the_tax(books):
    books.play("add_unit", name="box", category="each", factor="12")
    number = books.order("24", "INCL10")

    books.play("receive_purchase_order", order=number, lines=[{"line": 1, "received": "2", "unit": "box"}])
    books.bill(number, "24")

    assert _left_out(books) == [("240.00", "24.00")]
    assert books.on_hand() == (Decimal("24"), Decimal("240.00"))
    assert books.balance(RECEIVED) == books.balance(VARIANCE) == 0


def test_one_bill_line_over_an_old_and_a_new_receipt_asks_for_two_lines(books, monkeypatch):
    number = books.order("10", "INCL10")
    _old_receipt(books, monkeypatch, number, "5")
    books.receive(number, "5")

    card = books.bill_card(number, "10")

    assert "5 of these 10 came in with the tax in their value. Use two lines, one for each receipt." in card["warnings"]


def test_a_tax_the_order_did_not_name_says_the_goods_came_in_at_the_full_price(books):
    number = books.order("10")
    books.receive(number)

    card = books.bill_card(number, taxes=["INCL10"])

    assert ("The order did not name this tax, so the goods came in at the full price. 10.00 shows as a price "
            "difference. If nothing is billed yet, cancel the receipt, put the tax on the order, and receive "
            "again.") in card["warnings"]


def test_a_bill_that_names_no_tax_while_its_receipt_left_it_out_says_where_the_tax_goes(books):
    number = books.order("10", "INCL10")
    books.receive(number)

    card = books.bill(number, taxes=[])

    assert ("The goods came in without the tax in their price (10.00). This bill does not claim it, so 10.00 goes to "
            "Purchase Price Variance as a cost.") in card["warnings"]
    assert _ends(books) == (0, Decimal("10.00"), Decimal("100.00"))


def test_a_landed_cost_on_an_untaxed_receipt_goes_onto_its_untaxed_value(books):
    number = books.order("10", "INCL10")
    books.receive(number)
    books.play("record_bill", supplier=SUPPLIER, lines=[{"account": "Electricity", "amount": "20.00"}])

    books.play("add_landed_cost", receipts=["PRN-2026-00001"], charge="20.00", bill="BILL-2026-00001")

    assert books.on_hand() == (Decimal("10"), Decimal("120.00"))
    assert books.balance(RECEIVED) == -Decimal("100.00")


def test_a_bill_takes_no_receipt_when_none_has_free_units_and_bills_as_goods_not_in_yet(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10", "INCL10")
    books.receive(number, "5")
    books.bill(number, "5")

    card = books.bill(number, "2")

    assert "lines.0.receipt" not in _filled(card)
    assert _filled(card)["lines.0.taxes"] == "INCL10"
    books.receive(number, "5")
    books.bill(number, "3")
    assert _ends(books) == (0, 0, Decimal("100.00"))


def test_a_bill_that_claims_another_tax_than_its_receipt_left_out_names_both_amounts(books, monkeypatch):
    books.play("add_tax_rate", name="RED", kind="purchase", rate="5", price_included=True)
    number = books.order("10", "RED")
    books.receive(number)
    books.play("change_tax_rate", tax="RED", rate="10", start="2026-11-20")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")

    card = books.bill(number)

    assert card["warnings"] == [
        "The price includes RED. The goods came in without 5.24 of tax, and this bill claims 10.00 by the rate of "
        "its day, so the 4.76 between them shows as a price difference."]
    assert _ends(books) == (0, -Decimal("4.76"), Decimal("104.76"))
    assert books.balance("Tax payable — RED") == Decimal("10.00")


def test_a_bill_over_receipts_whose_tax_went_down_and_up_again_names_the_summed_share_beside_its_claim(
        books, monkeypatch):
    books.play("add_tax_rate", name="RED", kind="purchase", rate="10", price_included=True)
    number = books.order("10", "RED")
    books.receive(number, "5")
    books.play("change_tax_rate", tax="RED", rate="5", start="2026-11-20")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-20")
    books.receive(number, "5")
    books.play("change_tax_rate", tax="RED", rate="10", start="2026-11-25")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")
    assert sorted(_left_out(books)) == [("50.00", "5.00"), ("52.38", "2.62")]

    card = books.bill(number)

    assert card["warnings"] == [
        "The price includes RED. The goods came in without 7.62 of tax, and this bill claims 10.00 by the rate of "
        "its day, so the 2.38 between them shows as a price difference."]
    assert _ends(books) == (0, -Decimal("2.38"), Decimal("102.38"))
    assert books.balance("Tax payable — RED") == Decimal("10.00")


def test_one_bill_line_over_a_receipt_of_a_0_percent_day_and_a_later_one_asks_for_two_lines(books, monkeypatch):
    books.play("add_tax_rate", name="RED", kind="purchase", rate="0", price_included=True)
    number = books.order("10", "RED")
    books.receive(number, "5")
    books.play("change_tax_rate", tax="RED", rate="10", start="2026-11-20")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")
    books.receive(number, "5")
    assert sorted(_left_out(books)) == [("50.00", "5.00"), ("55.00", "0.00")]

    card = books.bill(number)

    assert card["warnings"] == [
        "5 of these 10 came in with the tax in their value. Use two lines, one for each receipt.",
        _not_filled(number, "RED")]
    assert _ends(books) == (0, Decimal("5.00"), Decimal("105.00"))


def test_units_billed_first_whose_tax_goes_up_before_they_come_leave_the_difference_as_a_cost(books, monkeypatch):
    books.play("add_tax_rate", name="RED", kind="purchase", rate="0", price_included=True)
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = books.order("10", "RED")
    bill = books.bill(number)
    assert _filled(bill)["lines.0.taxes"] == "RED"
    books.play("change_tax_rate", tax="RED", rate="10", start="2026-11-20")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-25")

    receipt = books.card("receive_purchase_order", order=number, lines=[{"line": 1, "received": "10"}])
    books.approve(receipt)

    assert _rows(receipt)["Billed first"] == (
        "These 10 were billed before with the tax of their bill's day. The tax in their price went up before they "
        "came, so they come in at 100.00, and the 10.00 between the two taxes goes to Purchase Price Variance as a "
        "cost.")
    assert _ends(books) == (0, Decimal("10.00"), Decimal("100.00"))
    assert books.balance("Tax payable — RED") == 0
