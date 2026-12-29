"""A repeating invoice refuses a price far above the list price with the same words as an invoice of the same line: a
price with no unit that fits one case says so, and which unit to send; a line said in a unit gets no such words.

Stark Manufacturing in USD (the books of test_bill_delivered_order). Pear Chutney is kept by the "each" and bought in
the "case 16" at a list price of 1.85 for one each; each price is worked out from the list price and the factor.
"""
from __future__ import annotations

from decimal import Decimal

from tests.sales_stock.test_bill_delivered_order import ACME, _post, _refused, books  # noqa: F401 (the books fixture)
from tests.sales_stock.test_sale_units import CASE, FACTOR, LIST, _stocked

D = Decimal
CHUTNEY = "Pear Chutney"
CASE_PRICE = LIST * FACTOR  # the list price of one case, sent as the price of one each


def _hint() -> str:
    return f" The list price of one {CASE} is {CASE_PRICE:.2f}: if the price is for a case, send unit {CASE}."


def _line(rate: Decimal, **more) -> dict:
    return {"item": CHUTNEY, "quantity": "1", "rate": f"{rate:.2f}", **more}


def _invoice_text(eng, owner, line: dict) -> str:
    out = _refused(eng, owner, "create_invoice", {"customer": ACME, "items": [line]})
    assert out["code"] == "rate_excessive"
    return out["text"]


def _schedule(eng, owner) -> str:
    return _post(eng, owner, "create_recurring_invoice", {"customer": ACME, "unit": "month", "items": [
        {"item": CHUTNEY, "quantity": str(FACTOR)}]})["data"]["number"]


def test_a_new_repeating_invoice_says_what_an_invoice_says_of_a_case_price_with_no_unit(books):
    eng, owner = books
    _stocked(eng, owner)
    text = _invoice_text(eng, owner, _line(CASE_PRICE))
    assert text.endswith(_hint())
    out = _refused(eng, owner, "create_recurring_invoice", {"customer": ACME, "unit": "month",
                                                            "items": [_line(CASE_PRICE)]})
    assert out["code"] == "rate_excessive"
    assert out["text"] == text


def test_a_change_of_a_repeating_invoice_says_what_an_invoice_says_of_a_case_price_with_no_unit(books):
    eng, owner = books
    _stocked(eng, owner)
    number = _schedule(eng, owner)
    text = _invoice_text(eng, owner, _line(CASE_PRICE))
    out = _refused(eng, owner, "change_recurring_invoice", {"recurring": number, "items": [_line(CASE_PRICE)]})
    assert out["code"] == "rate_excessive"
    assert out["text"] == text


def test_a_line_said_in_a_unit_gets_no_words_of_a_case_and_the_same_price_of_one_each_does(books):
    eng, owner = books
    _stocked(eng, owner)
    number = _schedule(eng, owner)
    # a case at the price of a case of cases: one each comes to the price of a case, far above its list price
    in_cases = _line(CASE_PRICE * FACTOR, unit=CASE)
    text = _invoice_text(eng, owner, in_cases)
    assert "send unit" not in text
    for action, fields in (("create_recurring_invoice", {"customer": ACME, "unit": "month"}),
                           ("change_recurring_invoice", {"recurring": number})):
        said = _refused(eng, owner, action, {**fields, "items": [in_cases]})
        assert said["code"] == "rate_excessive"
        assert said["text"] == text
        bare = _refused(eng, owner, action, {**fields, "items": [_line(CASE_PRICE)]})
        assert bare["text"] == text + _hint()
