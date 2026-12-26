"""A serial row on a card shows the quantity it records, through the door.

Every proposed card is checked so that each figure it records appears in its row's text. A serial row records the
quantity of its units, so its text names that quantity in the item's unit word, as a lot row does: an invoice, a
delivery or a customer return of one unit reads "1 each, serial P-102", a receipt of a range reads "10 each: SN-001 to
SN-010". Serial numbers that end in digits other than a lone 1 are the ones the check used to refuse.
"""
from __future__ import annotations

import pytest
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_stock import serials

TODAY = "2026-11-15"
SUPPLIER = "Elm Bearing Foundry"
CUSTOMER = "Wayne Enterprises"
PUMP = "Pump"
MAIN = "Main Warehouse"


@pytest.fixture
def pumps(monkeypatch):
    """Own books with a supplier, a customer and a pump kept in stock each by its serial number."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company", {
            "name": "Serial Rows Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"})
        _play(eng, owner, "add_supplier", {"name": SUPPLIER})
        _play(eng, owner, "add_customer", {"name": CUSTOMER})
        _play(eng, owner, "add_item", {"name": PUMP, "price": "250.00", "unit": "each", "kind": "stock",
                                       "valuation_method": "fifo", "serial_tracked": True})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _card(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    return card


def _approve(eng, owner, card):
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _play(eng, owner, action, fields):
    return _approve(eng, owner, _card(eng, owner, action, fields))


def _row(card, label):
    found = [row for row in card["rows"] if row["label"] == label]
    assert len(found) == 1, card["rows"]
    return found[0]


def _receive_goods(eng, owner, first, count):
    _play(eng, owner, "record_goods_received", {
        "supplier": SUPPLIER, "warehouse": MAIN, "settlement": "still_owed",
        "lines": [{"item": PUMP, "quantity": str(count), "rate": "180.00", "first_serial": first,
                   "serial_count": count}]})


def test_rows_name_their_quantity_in_the_unit_word():
    assert serials.issue_row("P-102", "each") == {
        "label": "Serial P-102", "value": "1 each, serial P-102", "figures": [{"text": "1", "kind": "quantity"}]}
    assert serials.range_row([f"SN-{n:03d}" for n in range(1, 11)], "box") == {
        "label": "Serials", "value": "10 box: SN-001 to SN-010", "figures": [{"text": "10", "kind": "quantity"}]}
    assert serials.range_row(["S-9"], "each") == {
        "label": "Serials", "value": "1 each, serial S-9", "figures": [{"text": "1", "kind": "quantity"}]}


def test_the_move_row_without_a_unit_word_records_no_figure():
    assert serials.issue_row("P-102") == {"label": "Serial P-102", "value": "P-102"}


def test_an_invoice_of_one_serial_unit_proposes_its_card(pumps):
    eng, owner = pumps
    _receive_goods(eng, owner, "P-101", 3)
    card = _card(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": PUMP, "quantity": "1", "rate": "250.00", "serial": "P-102"}]})
    row = _row(card, "Serial P-102")
    assert row["value"] == "1 each, serial P-102"
    assert row["amounts"] == ["1"]


def test_a_receipt_of_ten_serials_proposes_its_card(pumps):
    eng, owner = pumps
    order = _play(eng, owner, "create_purchase_order", {
        "supplier": SUPPLIER, "delivery_date": "2026-11-20",
        "lines": [{"item": PUMP, "quantity": "10", "rate": "180.00"}]})["data"]["number"]
    card = _card(eng, owner, "receive_purchase_order", {
        "order": order, "warehouse": MAIN,
        "lines": [{"item": PUMP, "received": "10", "first_serial": "SN-001", "serial_count": "10"}]})
    assert _row(card, "Serials")["value"] == "10 each: SN-001 to SN-010"


def _delivery_card(eng, owner, serial):
    _receive_goods(eng, owner, "SN-001", 10)
    order = _play(eng, owner, "create_sales_order", {
        "customer": CUSTOMER, "delivery_date": "2026-11-20",
        "items": [{"item": PUMP, "quantity": "1"}]})["data"]["number"]
    return _card(eng, owner, "deliver_order", {
        "order": order, "items": [{"item": PUMP, "quantity": "1", "serial": serial}]})


def test_a_delivery_of_a_serial_unit_ending_in_digits_proposes_its_card(pumps):
    eng, owner = pumps
    card = _delivery_card(eng, owner, "SN-007")
    row = _row(card, "Serial SN-007")
    assert row["value"] == "1 each, serial SN-007"
    assert row["amounts"] == ["1"]
    assert _approve(eng, owner, card)["data"]["number"]


def test_a_customer_return_of_a_serial_unit_proposes_its_card(pumps):
    eng, owner = pumps
    delivered = _approve(eng, owner, _delivery_card(eng, owner, "SN-010"))["data"]["number"]
    card = _card(eng, owner, "record_sales_return", {
        "delivery": delivered, "items": [{"item": PUMP, "quantity": "1", "serial": "SN-010"}]})
    row = _row(card, "Serial SN-010")
    assert row["value"] == "1 each, serial SN-010"
    assert row["amounts"] == ["1"]
    assert _approve(eng, owner, card)["data"]["number"]


def test_the_answer_of_a_delivery_names_the_serial_numbers(pumps):
    eng, owner = pumps
    answer = _approve(eng, owner, _delivery_card(eng, owner, "SN-004"))
    assert answer["text"].endswith(" Serial numbers: SN-004.")
    assert answer["data"]["serials"] == ["SN-004"]
