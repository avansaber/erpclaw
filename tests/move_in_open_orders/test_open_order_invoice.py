"""Invoicing an order brought in with goods delivered before the move: the pre-move quantity bills at the
order's rate with no cost line, alone or with what ships after the move, and the order completes."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_sales import tables as t

from open_order_books import (ACTION, books, books_amounts, deliver, figures, listed,  # noqa: F401
                              open_order, postings, run)

D = Decimal


def _invoice_id(b, number: str) -> str:
    with b.engine.connect() as conn:
        return conn.execute(select(t.invoice.c.id).where(
            t.invoice.c.company_id == b.company, t.invoice.c.number == number)).scalar_one()


def test_an_order_delivered_before_the_move_invoices_with_no_cost(books):
    b = books
    run(b, ACTION, open_order("Hooli", [{"item": "Copper Wire", "quantity": "6", "delivered_before_move": "6"}],
                              "OLD-201"))
    assert listed(b, "delivered")["count"] == 1
    card, out = run(b, "create_invoice", {"customer": "Hooli", "order": "SO-2026-00001"})
    assert figures(card)["Item"] == ["28.00", "168.00"], card.card
    assert figures(card)["Total"] == ["168.00"], card.card
    assert books_amounts(card) == ["168.00", "168.00"], card.card
    number = out.data["number"]
    assert out.data["total"] == "168.00", out.text
    iid = _invoice_id(b, number)
    assert b.posting("sales_invoice", iid) == sorted([
        ("1200", "Hooli", D("168.00"), D("0.00")), ("4100", None, D("0.00"), D("168.00"))])
    assert [p for p in postings(b) if p[0] != "sales_invoice" and p[0] != "stock_receipt"] == []
    assert b.head("Copper Wire", "Main Warehouse")[0] == D("60")
    data = listed(b, "completed")
    assert data["count"] == 1, data
    row = data["rows"][0]
    assert (row["number"], row["status"], row["import_ref"]) == ("SO-2026-00001", "completed", "OLD-201")
    assert row["lines"] == [{"line": 1, "item": "Copper Wire", "ordered": "6", "delivered": "6",
                             "invoiced": "6", "due": "0", "pre_move": "6"}], row


def test_the_rest_ships_and_invoices_on_top_of_the_pre_move_quantity(books):
    b = books
    run(b, ACTION, open_order("Acme Corporation",
                              [{"item": "Copper Wire", "quantity": "4", "delivered_before_move": "2"}], "OLD-301"))
    assert deliver(b, "SO-2026-00001", "Copper Wire", "2") == "DN-2026-00001"
    with b.engine.connect() as conn:
        did = conn.execute(select(t.delivery.c.id).where(
            t.delivery.c.company_id == b.company, t.delivery.c.number == "DN-2026-00001")).scalar_one()
    assert b.posting("sales_delivery", did) == sorted([
        ("1300", None, D("0.00"), D("36.00")), ("5100", None, D("36.00"), D("0.00"))])
    assert b.head("Copper Wire", "Main Warehouse") == (D("58"), D("1044.00"))
    assert listed(b, "delivered")["count"] == 1
    card, out = run(b, "create_invoice", {"customer": "Acme Corporation", "order": "SO-2026-00001"})
    assert figures(card)["Item"] == ["28.00", "112.00"], card.card
    assert figures(card)["Total"] == ["112.00"], card.card
    assert books_amounts(card) == ["112.00", "112.00"], card.card
    assert out.data["total"] == "112.00", out.text
    assert b.posting("sales_invoice", _invoice_id(b, out.data["number"])) == sorted([
        ("1200", "Acme Corporation", D("112.00"), D("0.00")), ("4100", None, D("0.00"), D("112.00"))])
    assert b.head("Copper Wire", "Main Warehouse") == (D("58"), D("1044.00"))
    data = listed(b, "completed")
    assert data["count"] == 1, data
    assert data["rows"][0]["lines"] == [{"line": 1, "item": "Copper Wire", "ordered": "4", "delivered": "4",
                                         "invoiced": "4", "due": "0", "pre_move": "2"}], data


def test_a_cancelled_invoice_frees_the_pre_move_quantity_to_bill_again(books):
    b = books
    run(b, ACTION, open_order("Acme Corporation",
                              [{"item": "Copper Wire", "quantity": "4", "delivered_before_move": "2"}], "OLD-302"))
    deliver(b, "SO-2026-00001", "Copper Wire", "1")
    _, out = run(b, "create_invoice", {"customer": "Acme Corporation", "order": "SO-2026-00001"})
    first = out.data["number"]
    assert out.data["total"] == "84.00", out.text
    assert listed(b)["rows"][0]["lines"][0]["invoiced"] == "3"
    run(b, "cancel_invoice", {"invoice": first})
    row = listed(b)["rows"][0]
    assert row["lines"][0]["invoiced"] == "0", row
    _, out = run(b, "create_invoice", {"customer": "Acme Corporation", "order": "SO-2026-00001"})
    assert out.data["total"] == "84.00", out.text
    assert listed(b)["rows"][0]["lines"][0]["invoiced"] == "3"
