"""One price rule for every sales document: the rate the person said, else the customer's list rate, else the
item's own rate. The same table is asked of an order, an invoice, a quote and a repeating invoice, and the card
of each names the list when the list gave the rate."""
from __future__ import annotations

import pytest
from sqlalchemy import text

from price_list_books import Books

# customer, the rate said (none when the person said none), the rate every document must store
CASES = {
    "list": ("Mercado", None, "1.70"),
    "no list": ("Plain", None, "2.00"),
    "said price": ("Mercado", "1.90", "1.90"),
}


def _setup(engine) -> Books:
    b = Books(engine)
    b.customer("Mercado")
    b.customer("Plain")
    b.item("Salsa Jar", "2.00")
    for card in (("set_item_price", dict(price_list="Trade", item="Salsa Jar", rate="1.70")),
                 ("set_customer_price_list", dict(customer="Mercado", price_list="Trade"))):
        _, out = b.run(card[0], **card[1])
        assert out.status == "committed", out.text
    return b


def _item(rate: str | None) -> dict:
    line = {"item": "Salsa Jar", "quantity": 10}
    if rate is not None:
        line["rate"] = rate
    return line


def _stored(b: Books, sql: str, number: str) -> list[str]:
    with b.engine.connect() as conn:
        return [r[0] for r in conn.execute(text(sql), {"c": b.company, "n": number}).all()]


def _order(b, customer, rate):
    card, out = b.run("create_sales_order", customer=customer, items=[_item(rate)], delivery_date="2026-11-20")
    assert out.status == "committed", out.text
    return card, _stored(b, "SELECT l.rate FROM sales_order_line l JOIN sales_order o ON o.company_id = l.company_id"
                            " AND o.id = l.order_id AND o.revision = l.revision"
                            " WHERE o.company_id = :c AND o.number = :n", out.data["number"])


def _invoice(b, customer, rate):
    card, out = b.run("create_invoice", customer=customer, items=[_item(rate)])
    assert out.status == "committed", out.text
    return card, _stored(b, "SELECT l.rate FROM sales_invoice_line l JOIN sales_invoice i ON i.company_id = l.company_id"
                            " AND i.id = l.invoice_id WHERE i.company_id = :c AND i.number = :n", out.data["number"])


def _quote(b, customer, rate):
    card, out = b.run("create_estimate", customer=customer, items=[_item(rate)])
    assert out.status == "committed", out.text
    return card, _stored(b, "SELECT l.rate FROM sales_estimate_line l JOIN sales_estimate e ON e.company_id = l.company_id"
                            " AND e.id = l.estimate_id WHERE e.company_id = :c AND e.number = :n", out.data["number"])


def _repeating(b, customer, rate):
    card, out = b.run("create_recurring_invoice", customer=customer, items=[_item(rate)], unit="month",
                      start_date="2026-12-01")
    assert out.status == "committed", out.text
    return card, _stored(b, "SELECT l.rate FROM sales_recurring_line l JOIN sales_recurring r ON r.company_id = l.company_id"
                            " AND r.id = l.recurring_id WHERE r.company_id = :c AND r.number = :n", out.data["number"])


DOCUMENTS = {"order": _order, "invoice": _invoice, "quote": _quote, "repeating invoice": _repeating}


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("document", DOCUMENTS)
def test_each_document_prices_a_line_the_same_way(engine, document, case):
    customer, said, expected = CASES[case]
    b = _setup(engine)
    card, (stored,) = DOCUMENTS[document](b, customer, said)
    assert stored == expected
    filled = card.card["filled_in"] if "filled_in" in card.card else []
    shown = {(e["field"], e["value"]): e["text"] for e in filled}
    names_list = ("items.0.price_list", "Trade") in shown
    assert names_list == (case == "list")  # only a rate that the list gave names the list
    if names_list:
        assert shown[("items.0.price_list", "Trade")] == "Trade: Mercado is on the Trade price list."
        assert [e["why"] for e in filled if e["field"] == "items.0.price_list"] == ["customer_price_list"]
    (line,) = [v for k, v in card.card["lines"] if k == "Item"]
    assert f"@ {expected} " in line
