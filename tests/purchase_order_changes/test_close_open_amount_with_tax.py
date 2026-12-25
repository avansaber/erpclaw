"""The open amount of an order that carries tax, as the card that closes the rest of it shows it: the order total
and the bills both with their tax."""
from __future__ import annotations

from test_change_keeps_tax import DESK, HOUR, SUPPLIER, _billed, _line, company, day  # noqa: F401


def _close_card(company, number):
    card = company.card("close_purchase_orders", orders=[number])
    lines = dict(card.card["lines"])
    amounts = {a["label"]: a["value"] for a in card.card["amounts"]}
    return lines, amounts


def test_a_part_billed_order_with_tax_shows_the_open_amount_with_tax(company):
    number = company.order(_line(HOUR, "4", "50.00", "VAT10"))
    assert company.figures(number) == ("200.00", "20.00", "220.00")
    total, _ = company.bill(_billed(HOUR, "1", number))
    assert total == "55.00"
    lines, amounts = _close_card(company, number)
    assert lines[number] == "165.00 USD"
    assert amounts[number] == "165.00" and amounts["Total closed"] == "165.00"


def test_an_order_with_a_tax_on_top_and_a_tax_in_the_price_shows_what_the_bills_leave(company):
    number = company.order(_line(HOUR, "4", "50.00", "VAT10"), _line(DESK, "10", "12.00", "INCL20"))
    assert company.figures(number) == ("300.00", "40.00", "340.00")
    total, _ = company.bill(_billed(HOUR, "1", number), _billed(DESK, "5", number))
    assert total == "115.00"
    lines, _ = _close_card(company, number)
    assert lines[number] == "225.00 USD"


def test_a_fully_billed_order_with_tax_has_nothing_open(company):
    number = company.order(_line(HOUR, "2", "50.00", "VAT10"))
    total, _ = company.bill(_billed(HOUR, "2", number))
    assert total == "110.00"
    lines, _ = _close_card(company, number)
    assert lines[number] == "0.00 USD"


def _read(company, tool, **fields):
    from erpclaw_core import door

    out = door.act(company.engine, tool, fields, company.owner)
    assert out.get("kind") != "refused", out
    return out["data"]


def _open_everywhere(company, number):
    """The open amount of one order as the close card, the list of orders and the open-orders report each give it."""
    lines, _ = _close_card(company, number)
    listed = {r["number"]: r["open_value"] for r in _read(company, "list_purchase_orders")["orders"]}
    reported = {r["order"]: r["open_value"] for r in _read(company, "get_report", report="open_purchase_orders")["rows"]}
    return lines[number], listed[number], reported[number]


def test_a_bill_with_a_line_that_has_no_tax_leaves_the_order_its_own_tax_only(company):
    number = company.order(_line(HOUR, "4", "50.00", "VAT10"))
    total, _ = company.bill(_billed(HOUR, "1", number), {"account": "6200", "amount": "50.00", "taxes": []})
    assert total == "105.00"
    assert _open_everywhere(company, number) == ("165.00 USD", "165.00", "165.00")


def test_one_bill_of_a_taxed_and_an_untaxed_order_charges_each_its_own_tax(company):
    taxed = company.order(_line(HOUR, "4", "50.00", "VAT10"))
    plain = company.order(_line(DESK, "2", "30.00"))
    total, _ = company.bill(_billed(HOUR, "1", taxed), _billed(DESK, "1", plain))
    assert total == "85.00"
    assert _open_everywhere(company, taxed) == ("165.00 USD", "165.00", "165.00")
    assert _open_everywhere(company, plain) == ("30.00 USD", "30.00", "30.00")


def test_a_credit_of_a_taxed_and_an_untaxed_bill_line_gives_back_only_the_tax_of_the_taxed_one(company):
    taxed = company.order(_line(HOUR, "4", "50.00", "VAT10"))
    plain = company.order(_line(DESK, "2", "30.00"))
    bill = company.play("record_bill", supplier=SUPPLIER, lines=[
        _billed(HOUR, "1", taxed), _billed(DESK, "1", plain)]).data["number"]
    assert _open_everywhere(company, taxed) == ("165.00 USD", "165.00", "165.00")
    company.play("record_supplier_credit", bill=bill, lines=[
        {"bill_line": 1, "quantity": "1"}, {"bill_line": 2, "quantity": "1"}])
    assert _open_everywhere(company, taxed) == ("220.00 USD", "220.00", "220.00")
    assert _open_everywhere(company, plain) == ("60.00 USD", "60.00", "60.00")
