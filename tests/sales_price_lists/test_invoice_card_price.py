"""An invoice card that waits for approval goes old when the customer's list rate moves, and the words that tell
the person a rate was set after a document's date."""
from __future__ import annotations

from datetime import timedelta

from erpclaw_core import approvals
from erpclaw_core.contracts import Shown

from erpclaw_sales import price_lists
from erpclaw_sales.invoices import CreateInvoice, read_set_invoice
from erpclaw_sales.service import PricedLine
from erpclaw_core.money import to_decimal

from price_list_books import Books


def _books(engine) -> Books:
    b = Books(engine)
    b.customer("Mercado")
    b.item("Salsa Jar", "2.00")
    for name, args in (("set_item_price", dict(price_list="Trade", item="Salsa Jar", rate="1.70")),
                       ("set_customer_price_list", dict(customer="Mercado", price_list="Trade"))):
        _, out = b.run(name, **args)
        assert out.status == "committed", out.text
    return b


def test_a_waiting_invoice_card_is_old_when_the_list_rate_changes(engine):
    b = _books(engine)
    card = b.propose("create_invoice", customer="Mercado", items=[{"item": "Salsa Jar", "quantity": 10}])
    assert card.status == "card", card.text
    assert ("Total", "17.00 USD") in [tuple(x) for x in card.card["lines"]]
    with b.engine.connect() as conn:
        rows = read_set_invoice(b.ctx(conn), CreateInvoice(customer="Mercado", items=[
            {"item": "Salsa Jar", "quantity": 10}]))
    assert {kind for kind, _ in rows} >= {"sales_customer_price", "sales_item_price"}
    _, moved = b.run("set_item_price", price_list="Trade", item="Salsa Jar", rate="1.60")
    assert moved.status == "committed", moved.text
    out = approvals.approve(b.engine, card.approval_id, card.digest)
    assert out.status == "superseded", (out.status, out.text)
    fresh = out.card
    assert fresh is not None and ("Total", "16.00 USD") in [tuple(x) for x in fresh["lines"]]
    again = approvals.approve(b.engine, out.approval_id, out.digest)
    assert again.status == "committed", again.text
    assert again.data["total"] == "16.00"


def test_a_rate_set_after_the_date_is_named_with_the_rate_of_today(engine):
    b = _books(engine)
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        item = {"id": b.ids["Salsa Jar"], "name": "Salsa Jar"}
        line = PricedLine(item, to_decimal("10"), to_decimal("1.70"), to_decimal("17.00"), price_list="Trade")
        moved = price_lists.changed_on(ctx, b.ids["Mercado"], item["id"], ctx.today - timedelta(days=1))
        assert moved is not None and moved >= ctx.today - timedelta(days=1)
        sh = Shown(ctx.currency)
        price_lists.card_price_changes(sh, ctx, b.ids["Mercado"], [line], moved - timedelta(days=1))
        sh.title("t")
        card = sh.card()
        assert card.warnings == [f"The Trade price of Salsa Jar changed on {moved:%d %b %Y}. The books use the "
                                 "price of today, 1.70. Say the price if it was different."]
        assert [(a.kind, a.value) for a in card.amounts] == [("unit_price", "1.70")]
        # the same day, or a later one, and a line at the item's own rate or at a said rate: nothing to say
        quiet = Shown(ctx.currency)
        price_lists.card_price_changes(quiet, ctx, b.ids["Mercado"], [line], moved)
        own = PricedLine(item, to_decimal("10"), to_decimal("2.00"), to_decimal("20.00"))
        price_lists.card_price_changes(quiet, ctx, b.ids["Mercado"], [own], moved - timedelta(days=30))
        quiet.title("t")
        assert quiet.card().warnings == []
