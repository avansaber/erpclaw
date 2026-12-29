"""When a sale line names no warehouse, the invoice and the delivery card say why stock chose the one it did: the only
one, the item's own, the default of the books, the only one that holds enough, or the one that holds the serial.

Stark Manufacturing in USD (the books of test_bill_delivered_order), with a second warehouse, North Shed.
"""
from __future__ import annotations

from tests.sales_stock.test_bill_delivered_order import ACME, _approve, _card, _post, books  # noqa: F401

ONLY = "and it is the only one."


def _filled(card, field: str = "items.0.warehouse") -> tuple[str, str, str] | None:
    hit = [f for f in card.get("filled_in") or [] if f["field"] == field]
    return (hit[0]["value"], hit[0]["why"], hit[0]["text"]) if hit else None


def _invoice(eng, owner, item: str, qty: int) -> dict:
    return _card(eng, owner, "create_invoice", {"customer": ACME, "items": [{"item": item, "quantity": str(qty)}]})


def _second_warehouse(eng, owner, stock: dict) -> None:
    _post(eng, owner, "add_warehouse", {"name": "North Shed"})
    _post(eng, owner, "add_item", {"name": "Tile", "price": "4.00", "unit": "each", "kind": "stock",
                                   "valuation_method": "moving_average", "warehouse": "North Shed"})
    _post(eng, owner, "add_warehouse", {"name": "South Bay"})
    _post(eng, owner, "add_item", {"name": "Grout", "price": "6.00", "unit": "each", "kind": "stock",
                                   "valuation_method": "moving_average", "warehouse": "North Shed"})
    _post(eng, owner, "record_opening_stock", {"lines": [
        {"item": name, "warehouse": wh, "quantity": str(qty), "rate": "1.00"}
        for (name, wh), qty in stock.items()]})


def test_with_one_warehouse_the_words_stay_as_they_were(books):
    eng, owner = books
    assert _filled(_invoice(eng, owner, "Steel Beam", 2)) == (
        "Main Warehouse", "only_one", f"Main Warehouse: you did not name a warehouse, {ONLY}")


def test_the_items_own_warehouse_is_named_as_the_reason(books):
    eng, owner = books
    _second_warehouse(eng, owner, {("Tile", "North Shed"): 50, ("Tile", "Main Warehouse"): 50})
    value, why, text = _filled(_invoice(eng, owner, "Tile", 5))
    assert (value, why) == ("North Shed", "item_default")
    assert text == "North Shed: you did not name a warehouse, so the item's own warehouse is used."
    assert ONLY not in text


def test_the_default_of_the_books_and_the_only_one_that_holds_enough(books):
    eng, owner = books
    # the item's own warehouse holds 3, the default of the books 20, and a third one 50
    _second_warehouse(eng, owner, {("Grout", "North Shed"): 3, ("Grout", "Main Warehouse"): 20,
                                   ("Grout", "South Bay"): 50})
    value, why, text = _filled(_invoice(eng, owner, "Grout", 10))
    assert (value, why) == ("Main Warehouse", "company_default")
    assert text == "Main Warehouse: you did not name a warehouse, so the default warehouse of the books is used."
    value, why, text = _filled(_invoice(eng, owner, "Grout", 30))
    assert (value, why) == ("South Bay", "enough")
    assert text == "South Bay: you did not name a warehouse, and it is the only one that holds enough."


def test_the_delivery_card_says_the_reason_too(books):
    eng, owner = books
    _second_warehouse(eng, owner, {("Tile", "North Shed"): 50, ("Tile", "Main Warehouse"): 50})
    number = _post(eng, owner, "create_sales_order", {"customer": ACME, "items": [
        {"item": "Tile", "quantity": "8"}]})["data"]["number"]
    card = _card(eng, owner, "deliver_order", {"order": number, "items": [{"item": "Tile", "quantity": "8"}]})
    assert _filled(card) == ("North Shed", "item_default",
                             "North Shed: you did not name a warehouse, so the item's own warehouse is used.")
    _approve(eng, owner, card)


def _serial_lamps(eng, owner) -> None:
    """A lamp kept by serial number: one in Main Warehouse, one in North Shed."""
    _post(eng, owner, "add_item", {"name": "Brass Lamp", "price": "40.00", "unit": "each", "kind": "stock",
                                   "valuation_method": "fifo", "serial_tracked": True})
    _post(eng, owner, "add_warehouse", {"name": "North Shed"})
    _post(eng, owner, "add_supplier", {"name": "Fern Lighting"})
    for warehouse, serial in (("Main Warehouse", "BL-11"), ("North Shed", "BL-27")):
        _post(eng, owner, "record_goods_received", {
            "supplier": "Fern Lighting", "settlement": "still_owed", "warehouse": warehouse,
            "lines": [{"item": "Brass Lamp", "quantity": "1", "rate": "25.00", "serial": serial}]})


def test_the_warehouse_that_holds_the_serial_is_named_on_the_invoice_and_the_delivery(books):
    eng, owner = books
    _serial_lamps(eng, owner)
    card = _card(eng, owner, "create_invoice", {"customer": ACME, "items": [
        {"item": "Brass Lamp", "quantity": "1", "serial": "BL-27"}]})
    assert _filled(card) == ("North Shed", "serial", "North Shed: you did not name a warehouse, and BL-27 is there.")
    number = _post(eng, owner, "create_sales_order", {"customer": ACME, "items": [
        {"item": "Brass Lamp", "quantity": "1"}]})["data"]["number"]
    card = _card(eng, owner, "deliver_order", {"order": number, "items": [
        {"item": "Brass Lamp", "quantity": "1", "serial": "BL-11"}]})
    assert _filled(card) == ("Main Warehouse", "serial",
                             "Main Warehouse: you did not name a warehouse, and BL-11 is there.")
    _approve(eng, owner, card)
