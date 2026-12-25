"""A sale at the till for a named customer takes that customer's price list rate, else the item's own rate, and
the card and the invoice show the same rate."""
from sqlalchemy import select

from erpclaw_sales import tables as sales
from tests.pos.scenarios import Counter


def _books(engine) -> Counter:
    c = Counter(engine).start(with_goods=False)
    c.play("add_customer", name="Mercado")
    c.play("set_item_price", price_list="Trade", item="Gift Wrap", rate="1.50")
    c.play("set_customer_price_list", customer="Mercado", price_list="Trade")
    return c


def _invoice_rate(engine, number):
    with engine.connect() as conn:
        invoice_id = conn.scalar(select(sales.invoice.c.id).where(sales.invoice.c.number == number))
        return conn.scalar(select(sales.invoice_line.c.rate).where(sales.invoice_line.c.invoice_id == invoice_id))


def test_named_customer_pays_the_list_rate_and_the_walk_in_the_item_rate(engine):
    c = _books(engine)
    line = dict(item="Gift Wrap", quantity="10", taxes=[])
    listed = c.sale(customer="Mercado", lines=[line], cash_tendered="20.00")
    walk_in = c.sale(lines=[line], cash_tendered="30.00")
    said = c.sale(customer="Mercado", lines=[dict(line, rate="1.90")], cash_tendered="30.00")
    shown = {name: [r["value"] for r in card["rows"] if r["label"] == "Item"][0]
             for name, card in (("list", listed), ("walk-in", walk_in), ("said", said))}
    assert shown == {"list": "Gift Wrap · 10 each at 1.50 = 15.00 USD",
                     "walk-in": "Gift Wrap · 10 each at 2.00 = 20.00 USD",
                     "said": "Gift Wrap · 10 each at 1.90 = 19.00 USD"}
    rates = [_invoice_rate(c.engine, c.approve(card)["data"]["invoice"]) for card in (listed, walk_in, said)]
    assert [str(r) for r in rates] == ["1.50", "2.00", "1.90"]
