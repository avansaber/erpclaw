"""The list rate through the documents: an order with a discount, the invoice from the order, a change that
keeps a kept line's rate and prices a new line from the list, and a converted estimate that keeps its rates."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import text

from erpclaw_sales.orders import CreateSalesOrder, preview_sales_order

from price_list_books import Books

D = Decimal


def _filled(preview) -> list[tuple[str, str]]:
    return [(e["field"], e["value"]) for e in preview.card.filled_in]


def _lines(preview) -> list[tuple[str, str]]:
    return list(preview.card.lines)


def _order_lines(b: Books) -> list[dict]:
    with b.engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(
            "SELECT line_no, quantity, rate, amount FROM sales_order_line WHERE company_id = :c"
            " AND revision = (SELECT revision FROM sales_order WHERE company_id = :c)"
            " ORDER BY line_no"), {"c": b.company}).mappings().all()]


def _invoice_lines(b: Books, number: str) -> list[dict]:
    with b.engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(
            "SELECT il.quantity, il.rate, il.amount FROM sales_invoice_line il"
            " JOIN sales_invoice i ON i.company_id = il.company_id AND i.id = il.invoice_id"
            " WHERE il.company_id = :c AND i.number = :n ORDER BY il.line_no"),
            {"c": b.company, "n": number}).mappings().all()]


def test_list_rate_then_order_discount_and_the_invoice_from_the_order(engine):
    b = Books(engine)
    b.customer("Initech")
    b.item("Circuit Board", "45.00")
    _, first = b.run("set_item_price", price_list="Wholesale", item="Circuit Board", rate="40.00")
    assert first.status == "committed", first.text
    _, linked = b.run("set_customer_price_list", customer="Initech", price_list="Wholesale")
    assert linked.status == "committed", linked.text
    with b.engine.connect() as conn:
        preview = preview_sales_order(b.ctx(conn), CreateSalesOrder(
            customer="Initech", items=[{"item": "Circuit Board", "quantity": 5}],
            delivery_date=date(2026, 11, 20), discount_percent=10))
    assert ("Item", "5 x Circuit Board @ 40.00 = 200.00") in _lines(preview)
    assert ("Net", "200.00 USD") in _lines(preview)
    assert ("Discount", "20.00 USD (10%)") in _lines(preview)
    assert ("Total", "180.00 USD") in _lines(preview)
    assert _filled(preview) == [("items.0.price_list", "Wholesale")]
    _, so = b.run("create_sales_order", customer="Initech",
                  items=[{"item": "Circuit Board", "quantity": 5}],
                  delivery_date="2026-11-20", discount_percent=10)
    assert so.status == "committed", so.text
    assert so.data["total"] == "180.00", so.data
    number = so.data["number"]
    _, dl = b.run("deliver_order", order=number)
    assert dl.status == "committed", dl.text
    _, inv = b.run("create_invoice", customer="Initech", order=number)
    assert inv.status == "committed", inv.text
    assert inv.data["total"] == "180.00", inv.data
    (line,) = _invoice_lines(b, inv.data["number"])
    assert (line["rate"], line["amount"]) == ("40.00", "200.00")


def test_invoice_for_a_listed_customer_bills_the_order_rates(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    _, first = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="25.00")
    assert first.status == "committed", first.text
    _, linked = b.run("set_customer_price_list", customer="Hooli", price_list="Wholesale")
    assert linked.status == "committed", linked.text
    _, so = b.run("create_sales_order", customer="Hooli",
                  items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert so.data["total"] == "100.00", so.data
    _, dl = b.run("deliver_order", order=so.data["number"])
    assert dl.status == "committed", dl.text
    _, inv = b.run("create_invoice", customer="Hooli", order=so.data["number"])
    assert inv.status == "committed", inv.text
    assert inv.data["total"] == "100.00", inv.data
    (line,) = _invoice_lines(b, inv.data["number"])
    assert (line["rate"], line["amount"]) == ("25.00", "100.00")


def test_change_keeps_a_kept_line_rate_and_prices_a_new_line_from_the_list(engine):
    from erpclaw_sales import order_change as oc

    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    b.item("Circuit Board", "45.00")
    _, first = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="25.00")
    assert first.status == "committed", first.text
    _, board = b.run("set_item_price", price_list="Wholesale", item="Circuit Board", rate="40.00")
    assert board.status == "committed", board.text
    _, linked = b.run("set_customer_price_list", customer="Hooli", price_list="Wholesale")
    assert linked.status == "committed", linked.text
    _, so = b.run("create_sales_order", customer="Hooli",
                  items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert so.data["total"] == "100.00", so.data
    _, moved = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="20.00")
    assert moved.status == "committed", moved.text
    number = so.data["number"]
    with b.engine.connect() as conn:
        preview = oc.preview_change(b.ctx(conn), oc.ChangeSalesOrder(
            order=number, items=[oc.ChangeItem(item="Copper Wire", quantity=D(4)),
                                 oc.ChangeItem(item="Circuit Board", quantity=D(1))]))
    assert ("Item", "4 x Copper Wire @ 25.00 = 100.00") in _lines(preview)
    assert ("Item", "1 x Circuit Board @ 40.00 = 40.00") in _lines(preview)
    assert ("Total", "140.00 USD") in _lines(preview)
    assert _filled(preview) == [("items.1.price_list", "Wholesale")]
    _, out = b.run("change_sales_order", order=number,
                   items=[{"item": "Copper Wire", "quantity": 4},
                          {"item": "Circuit Board", "quantity": 1}])
    assert out.status == "committed", out.text
    assert out.data["total"] == "140.00", out.data
    assert [(ln["rate"], ln["amount"]) for ln in _order_lines(b)] == [
        ("25.00", "100.00"), ("40.00", "40.00")]


def test_converted_estimate_keeps_its_quoted_rates(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    _, first = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="25.00")
    assert first.status == "committed", first.text
    _, linked = b.run("set_customer_price_list", customer="Hooli", price_list="Wholesale")
    assert linked.status == "committed", linked.text
    _, est = b.run("create_estimate", customer="Hooli",
                   items=[{"item": "Copper Wire", "quantity": 2, "rate": "30.00"}])
    assert est.status == "committed", est.text
    _, out = b.run("convert_estimate", estimate=est.data["number"])
    assert out.status == "committed", out.text
    assert out.data["total"] == "60.00", out.data
    (line,) = _invoice_lines(b, out.data["number"])
    assert (line["rate"], line["amount"]) == ("30.00", "60.00")


def test_clearing_the_link_prices_new_orders_at_the_standard_rate(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    _, first = b.run("set_item_price", price_list="Wholesale", item="Copper Wire", rate="25.00")
    assert first.status == "committed", first.text
    _, linked = b.run("set_customer_price_list", customer="Hooli", price_list="Wholesale")
    assert linked.status == "committed", linked.text
    _, cleared = b.run("set_customer_price_list", customer="Hooli", clear=True)
    assert cleared.status == "committed", cleared.text
    assert cleared.data == {"customer": "Hooli", "price_list": None}, cleared.data
    _, so = b.run("create_sales_order", customer="Hooli",
                  items=[{"item": "Copper Wire", "quantity": 4}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    assert so.data["total"] == "112.00", so.data
