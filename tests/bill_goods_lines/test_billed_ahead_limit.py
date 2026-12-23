"""Limits of the closing step that the release text states.

A line billed above its received units (inside the quantity tolerance) is not closed: its rest stays in
Stock Received Not Billed, and the received not billed report shows it, until the rest comes in or is credited.

A receipt that has to move a closing amount, or the cancel that turns one back, is refused at its card, with
nothing saved, when a tag of the order line was frozen since.
"""
from __future__ import annotations

from decimal import Decimal

from test_closing_cards import _written, books  # noqa: F401  (the fixture)
from test_credit_on_taxed_bill import RECEIVED, ROD, SUPPLIER, VARIANCE

D = Decimal


def test_a_line_billed_above_its_received_units_keeps_its_rest_until_the_rest_comes_in(books):
    books.play("set_match_tolerances", quantity_percent="50")
    number = books.order("4", "10.00")
    books.receive(number, "3")
    books.bill(number, "4")
    kept = books.report()
    assert kept == D("-10.00") and kept == -books.balance(RECEIVED)
    assert books.rows() == []
    assert books.balance(VARIANCE) == 0
    books.receive(number, "1")
    books.whole()
    assert books.balance(VARIANCE) == 0


def test_a_line_billed_above_its_received_units_closes_when_the_rest_is_credited(books):
    books.play("set_match_tolerances", quantity_percent="50")
    number = books.order("4", "10.00")
    books.receive(number, "3")
    bill = books.bill(number, "4")
    kept = books.report()
    assert kept == D("-10.00") and kept == -books.balance(RECEIVED)
    assert books.rows() == []
    books.credit(bill, "1")
    books.whole()


def _tagged_order(books, quantity="3", rate="3.3333") -> str:
    """An order whose one line carries the tag Project: North, with the tag made first."""
    books.play("add_dimension_kind", name="Project")
    books.play("add_dimension_value", kind="Project", name="North")
    line = {"item": ROD, "quantity": quantity, "rate": rate, "dimensions": {"Project": "North"}}
    return books.play("create_purchase_order", supplier=SUPPLIER, delivery_date="2026-11-20",
                      lines=[line])["data"]["number"]


def test_a_frozen_tag_of_the_order_line_refuses_the_receipt_that_has_to_move_an_amount(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = _tagged_order(books)
    for _ in range(3):
        books.bill(number, "1")
    books.play("freeze_dimension_value", kind="Project", value="North")
    before = _written(books)

    out = books.refused("receive_purchase_order", order=number, lines=[{"line": 1, "received": "3"}])
    assert out["kind"] == "refusal" and out["code"] == "dimension_value_frozen", out
    assert "North" in out["text"], out
    assert _written(books) == before
    assert books.rows() == []

    books.play("freeze_dimension_value", kind="Project", value="North", frozen=False)
    books.receive(number, "3")
    assert [str(r["amount"]) for r in books.rows()] == ["0.01"]
    books.whole()


def test_a_frozen_tag_of_the_order_line_refuses_the_cancel_that_turns_a_closing_amount_back(books):
    books.play("set_match_tolerances", bill_needs_receipt=False)
    number = _tagged_order(books)
    for _ in range(3):
        books.bill(number, "1")
    books.receive(number, "3")
    assert [str(r["amount"]) for r in books.rows()] == ["0.01"]
    books.play("freeze_dimension_value", kind="Project", value="North")
    before = _written(books)

    out = books.refused("cancel_purchase_receipt", receipt="PRN-2026-00001")
    assert out["kind"] == "refusal" and out["code"] == "dimension_value_frozen", out
    assert _written(books) == before
    assert books.balance(RECEIVED) == 0


def test_a_frozen_tag_of_the_order_line_refuses_the_return_that_has_to_move_an_amount(books):
    number = _tagged_order(books, "2", "0.025")
    books.receive(number, "2")
    books.bill(number, "1")
    books.play("freeze_dimension_value", kind="Project", value="North")
    before = _written(books)
    fields = {"receipt": "PRN-2026-00001", "lines": [{"line": 1, "quantity": "1"}]}

    out = books.refused("return_to_supplier", **fields)
    assert out["kind"] == "refusal" and out["code"] == "dimension_value_frozen", out
    assert _written(books) == before
    assert books.rows() == []

    books.play("freeze_dimension_value", kind="Project", value="North", frozen=False)
    books.play("return_to_supplier", **fields)
    assert [str(r["amount"]) for r in books.rows()] == ["-0.01"]
    books.whole()
