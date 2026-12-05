"""An issue with no reservation above the free stock is refused with the free figure, on the invoice
and on the delivery; at the free figure it passes; above what is on hand the physical check still
refuses first, with or without a reservation."""
from __future__ import annotations

from decimal import Decimal

from issue_reservation_books import fresh, refused, reserve

D = Decimal


def test_an_invoice_above_free_is_refused_with_the_free_figure(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    assert made.status == "committed", made.text
    r = refused(b, "create_invoice", {"customer": "Acme Corporation", "items": [
        {"item": "Widget", "quantity": "70"}]})
    assert r.code == "short_available"
    assert r.data == {"warehouse": b.ids["Main Warehouse"], "free": "60"}
    assert "60" in str(r)
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))


def test_a_delivery_above_free_is_refused_with_the_free_figure(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    assert made.status == "committed", made.text
    _, ordered = b.run("create_sales_order", customer="Acme Corporation",
                       items=[{"item": "Widget", "quantity": "70"}], delivery_date="2026-11-30")
    assert ordered.status == "committed", ordered.text
    r = refused(b, "deliver_order", {"order": ordered.data["number"], "items": [
        {"item": "Widget", "quantity": "70"}]})
    assert r.code == "short_available"
    assert r.data == {"warehouse": b.ids["Main Warehouse"], "free": "60"}
    assert "60" in str(r)
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))


def test_an_issue_at_the_free_figure_passes(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    assert made.status == "committed", made.text
    card, out = b.run("create_invoice", customer="Acme Corporation",
                      items=[{"item": "Widget", "quantity": "60"}])
    assert card.status == "card", card.text
    assert out.status == "committed", out.text
    assert b.head("Widget", "Main Warehouse") == (D("40"), D("480.00"))
    b.verify()


def test_above_on_hand_the_physical_check_still_refuses_first(engine):
    b = fresh(engine)
    _, made = reserve(b, item="Widget", quantity="40", purpose="Job 12")
    number = made.data["number"]
    plain = refused(b, "create_invoice", {"customer": "Acme Corporation", "items": [
        {"item": "Widget", "quantity": "110"}]})
    assert plain.code == "insufficient_stock"
    named = refused(b, "create_invoice", {"customer": "Acme Corporation", "items": [
        {"item": "Widget", "quantity": "110", "reservation": number}]})
    assert named.code == "insufficient_stock"
    assert b.head("Widget", "Main Warehouse") == (D("100"), D("1200.00"))
