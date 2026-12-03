"""An invoice of an order with a discount takes its share of that discount, through the door on fresh
made-up books.

An invoice that states its own discount on a discounted order is refused. Else it takes the discount billed so
far (the order's money times the net billed so far over the order's net, rounded half up) less the discount of
the order's earlier live invoices, stored as a fixed amount with no percent. The last invoice takes the rest, so
the sum is exact; a cancelled invoice frees its share as it frees its quantities. An order with no discount
takes an invoice discount as today.
"""
from __future__ import annotations

from decimal import Decimal

from discount_order_books import _invoice, _order, _play, _posting_lines, _refuse, _rows, books  # noqa: F401

D = Decimal


def _order_with(eng, owner, monkeypatch, items, discount, customer="Initech"):
    _card, posted = _play(eng, owner, "create_sales_order",
                          {"customer": customer, "items": items, "delivery_date": "2026-11-22",
                           **discount},
                          monkeypatch)
    return posted["data"]["number"]


def _deliver(eng, owner, monkeypatch, order, items):
    _card, posted = _play(eng, owner, "deliver_order", {"order": order, "items": items}, monkeypatch)
    return posted["data"]


def _bill(eng, owner, monkeypatch, customer, order, extra=None):
    return _play(eng, owner, "create_invoice", {"customer": customer, "order": order, **(extra or {})},
                 monkeypatch)


def test_full_invoice_takes_the_whole_discount(books, monkeypatch):
    eng, owner = books
    order = _order_with(eng, owner, monkeypatch,
                        [{"item": "Motor Housing Unit", "quantity": "2"}], {"discount_percent": 10},
                        customer="Pied Piper")
    assert _order(eng, order)["total"] == D("216.00")
    _deliver(eng, owner, monkeypatch, order, [{"item": "Motor Housing Unit", "quantity": "2"}])
    card, posted = _bill(eng, owner, monkeypatch, "Pied Piper", order)
    figures = _rows(card)
    assert figures["Item"] == ["120.00", "240.00"], figures
    assert figures["Net"] == ["240.00"], figures
    assert figures["Discount"] == ["24.00"], figures
    assert figures["Total"] == ["216.00"], figures
    assert posted["data"]["total"] == "216.00"
    inv = _invoice(eng, posted["data"]["number"])
    assert (inv["discount_percent"], inv["discount_amount"]) == (None, D("24.00"))
    assert _posting_lines(eng, "sales_invoice", inv["id"]) == [
        ("1200", "debit", D("216.00"), "Pied Piper"),
        ("4100", "credit", D("216.00"), None)]


def test_two_part_invoices_split_the_discount(books, monkeypatch):
    eng, owner = books
    order = _order_with(eng, owner, monkeypatch,
                        [{"item": "Circuit Board", "quantity": "3"}], {"discount_amount": "10.00"})
    assert _order(eng, order)["total"] == D("125.00")
    _deliver(eng, owner, monkeypatch, order, [{"item": "Circuit Board", "quantity": "1"}])
    card, first = _bill(eng, owner, monkeypatch, "Initech", order)
    figures = _rows(card)
    assert figures["Item"] == ["45.00", "45.00"], figures
    assert figures["Net"] == ["45.00"], figures
    assert figures["Discount"] == ["3.33"], figures
    assert figures["Total"] == ["41.67"], figures
    assert first["data"]["total"] == "41.67"
    _deliver(eng, owner, monkeypatch, order, [{"item": "Circuit Board", "quantity": "2"}])
    card, second = _bill(eng, owner, monkeypatch, "Initech", order)
    figures = _rows(card)
    assert figures["Net"] == ["90.00"], figures
    assert figures["Discount"] == ["6.67"], figures
    assert figures["Total"] == ["83.33"], figures
    assert second["data"]["total"] == "83.33"
    got = [_invoice(eng, first["data"]["number"])["discount_amount"],
           _invoice(eng, second["data"]["number"])["discount_amount"]]
    assert got == [D("3.33"), D("6.67")], got
    assert sum(got, D("0")) == D("10.00")


def test_cancelled_invoice_frees_its_share(books, monkeypatch):
    eng, owner = books
    order = _order_with(eng, owner, monkeypatch,
                        [{"item": "Circuit Board", "quantity": "3"}], {"discount_amount": "10.00"})
    _deliver(eng, owner, monkeypatch, order, [{"item": "Circuit Board", "quantity": "1"}])
    _card, first = _bill(eng, owner, monkeypatch, "Initech", order)
    assert first["data"]["total"] == "41.67"
    _play(eng, owner, "cancel_invoice", {"invoice": first["data"]["number"]}, monkeypatch)
    card, again = _bill(eng, owner, monkeypatch, "Initech", order)
    figures = _rows(card)
    assert figures["Discount"] == ["3.33"], figures
    assert figures["Total"] == ["41.67"], figures
    _deliver(eng, owner, monkeypatch, order, [{"item": "Circuit Board", "quantity": "2"}])
    _card, last = _bill(eng, owner, monkeypatch, "Initech", order)
    assert last["data"]["total"] == "83.33"
    live = [_invoice(eng, again["data"]["number"])["discount_amount"],
            _invoice(eng, last["data"]["number"])["discount_amount"]]
    assert sum(live, D("0")) == D("10.00")
    assert _order(eng, order)["status"] == "completed"


def test_invoice_stating_its_own_discount_is_refused(books, monkeypatch):
    eng, owner = books
    order = _order_with(eng, owner, monkeypatch,
                        [{"item": "Circuit Board", "quantity": "3"}], {"discount_amount": "10.00"})
    _deliver(eng, owner, monkeypatch, order, [{"item": "Circuit Board", "quantity": "1"}])
    for extra in ({"discount_percent": 5}, {"discount_amount": "2.00"}):
        refused = _refuse(eng, owner, "create_invoice",
                          {"customer": "Initech", "order": order, **extra})
        assert refused["code"] == "order_has_discount", extra
        assert order in refused["text"], refused


def test_order_without_discount_still_takes_an_invoice_discount(books, monkeypatch):
    eng, owner = books
    order = _order_with(eng, owner, monkeypatch, [{"item": "Circuit Board", "quantity": "2"}], {})
    _deliver(eng, owner, monkeypatch, order, [{"item": "Circuit Board", "quantity": "2"}])
    card, posted = _bill(eng, owner, monkeypatch, "Initech", order, {"discount_percent": 10})
    figures = _rows(card)
    assert figures["Net"] == ["90.00"], figures
    assert figures["Discount"] == ["9.00"], figures
    assert figures["Total"] == ["81.00"], figures
    inv = _invoice(eng, posted["data"]["number"])
    assert (inv["discount_percent"], inv["discount_amount"]) == (D("10"), D("9.00"))


def test_tiny_share_stores_none_and_the_last_invoice_takes_the_rest(books, monkeypatch):
    eng, owner = books
    order = _order_with(eng, owner, monkeypatch,
                        [{"item": "Widget", "quantity": "100"}], {"discount_amount": "0.01"})
    assert _order(eng, order)["total"] == D("99.99")
    _deliver(eng, owner, monkeypatch, order, [{"item": "Widget", "quantity": "1"}])
    card, first = _bill(eng, owner, monkeypatch, "Initech", order)
    figures = _rows(card)
    assert "Discount" not in figures, figures
    assert figures["Total"] == ["1.00"], figures
    assert _invoice(eng, first["data"]["number"])["discount_amount"] is None
    _deliver(eng, owner, monkeypatch, order, [{"item": "Widget", "quantity": "99"}])
    card, last = _bill(eng, owner, monkeypatch, "Initech", order)
    figures = _rows(card)
    assert figures["Discount"] == ["0.01"], figures
    assert figures["Total"] == ["98.99"], figures
    assert last["data"]["total"] == "98.99"


def test_share_reaching_the_net_is_refused(books, monkeypatch):
    eng, owner = books
    order = _order_with(eng, owner, monkeypatch,
                        [{"item": "Widget", "quantity": "100"}], {"discount_amount": "99.99"})
    _deliver(eng, owner, monkeypatch, order, [{"item": "Widget", "quantity": "1"}])
    refused = _refuse(eng, owner, "create_invoice", {"customer": "Initech", "order": order})
    assert refused["code"] == "discount_exceeds_total", refused
