"""A reservation of another item or another warehouse cannot be used: the issue is refused as a
mismatch, naming the reservation and both places, and nothing moves."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from issue_reservation_books import DAY, fresh, refused, reserve

D = Decimal


def test_a_reservation_of_another_item_is_refused(engine):
    b = fresh(engine)
    b.item("Gadget", "30.00")
    b.receive("Gadget", "Main Warehouse", "50", "10.00", DAY)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    number = made.data["number"]
    r = refused(b, "create_invoice", {"customer": "Acme Corporation", "items": [
        {"item": "Gadget", "quantity": "10", "reservation": number}]})
    assert r.code == "reservation_mismatch"
    assert r.data == {"reservation": number}
    assert r.message == (f"{number} reserves Widget in Main Warehouse; "
                         "this line issues Gadget in Main Warehouse.")
    assert b.head("Gadget", "Main Warehouse") == (D("50"), D("500.00"))
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))


def test_a_reservation_of_another_warehouse_is_refused(engine):
    b = fresh(engine)
    b.warehouse("Leeds", b.stock_account("1133", "Finished Goods"))
    b.receive("Widget", "Leeds", "50", "12.00", date(2026, 1, 2))
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    number = made.data["number"]
    r = refused(b, "create_invoice", {"customer": "Acme Corporation", "items": [
        {"item": "Widget", "quantity": "10", "warehouse": "Leeds", "reservation": number}]})
    assert r.code == "reservation_mismatch"
    assert r.data == {"reservation": number}
    assert r.message == (f"{number} reserves Widget in Main Warehouse; "
                         "this line issues Widget in Leeds.")
    assert b.head("Widget", "Leeds") == (D("50"), D("600.00"))
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))
