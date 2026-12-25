"""The edges of the one price rule: the day a list rate changed is the company's day, a waiting card of every
document goes old when the list rate moves, a repeating invoice keeps the rate it stored, and the card that puts
a customer on a list names the repeating invoices that keep their price."""
from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import text

from erpclaw_core import approvals
from erpclaw_core.contracts import Shown
from erpclaw_core.money import to_decimal

from erpclaw_sales import price_lists
from erpclaw_sales import tables as t
from erpclaw_sales.service import PricedLine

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


def _rate_set_at(b: Books, moment: dt.datetime) -> None:
    with b.engine.begin() as conn:
        conn.execute(t.item_price.update().where(t.item_price.c.company_id == b.company).values(updated_at=moment))


def _warnings(b: Books, zone: str, on: dt.date) -> list[str]:
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        ctx.extra["time_zone"] = zone
        line = PricedLine({"id": b.ids["Salsa Jar"], "name": "Salsa Jar"}, to_decimal("10"), to_decimal("1.70"),
                          to_decimal("17.00"), price_list="Trade")
        sh = Shown(ctx.currency)
        price_lists.card_price_changes(sh, ctx, b.ids["Mercado"], [line], on)
        sh.title("t")
        return sh.card().warnings


def test_a_rate_set_in_the_evening_west_of_utc_is_not_after_that_day(engine):
    b = _books(engine)
    # 18:00 on 26 Oct in Pago Pago (UTC-11) is 05:00 on 27 Oct in UTC
    _rate_set_at(b, dt.datetime(2026, 10, 27, 5, 0, tzinfo=dt.timezone.utc))
    assert _warnings(b, "Pacific/Pago_Pago", dt.date(2026, 10, 26)) == []
    assert _warnings(b, "Pacific/Pago_Pago", dt.date(2026, 10, 25)) == [
        "The Trade price of Salsa Jar changed on 26 Oct 2026. The books use the price of today, 1.70. "
        "Say the price if it was different."]


def test_a_rate_set_after_local_midnight_east_of_utc_is_after_the_day_before(engine):
    b = _books(engine)
    # 00:30 on 11 Nov in Berlin (UTC+1) is 23:30 on 10 Nov in UTC
    _rate_set_at(b, dt.datetime(2026, 11, 10, 23, 30, tzinfo=dt.timezone.utc))
    assert _warnings(b, "Europe/Berlin", dt.date(2026, 11, 10)) == [
        "The Trade price of Salsa Jar changed on 11 Nov 2026. The books use the price of today, 1.70. "
        "Say the price if it was different."]
    assert _warnings(b, "Europe/Berlin", dt.date(2026, 11, 11)) == []


def test_an_invoice_without_a_given_date_gets_no_price_change_warning(engine):
    b = _books(engine)
    _rate_set_at(b, dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone.utc))
    card = b.propose("create_invoice", customer="Mercado", items=[{"item": "Salsa Jar", "quantity": 10}])
    assert card.status == "card", card.text
    assert not [w for w in card.card.get("warnings", []) if "price of" in w]


DOCUMENTS = {
    "quote": ("create_estimate", dict(items=[{"item": "Salsa Jar", "quantity": 10}])),
    "repeating invoice": ("create_recurring_invoice", dict(items=[{"item": "Salsa Jar", "quantity": 10}],
                                                            unit="month", start_date="2026-12-01")),
}


@pytest.mark.parametrize("document", DOCUMENTS)
def test_a_waiting_card_goes_old_when_the_list_rate_changes(engine, document):
    b = _books(engine)
    contract, args = DOCUMENTS[document]
    card = b.propose(contract, customer="Mercado", **args)
    assert card.status == "card", card.text
    _, moved = b.run("set_item_price", price_list="Trade", item="Salsa Jar", rate="1.60")
    assert moved.status == "committed", moved.text
    out = approvals.approve(b.engine, card.approval_id, card.digest)
    assert out.status == "superseded", (out.status, out.text)
    assert "1.60" in str(out.card)


def test_a_repeating_invoice_keeps_the_list_rate_it_stored(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-02")
    b = _books(engine)
    _, made = b.run("create_recurring_invoice", customer="Mercado", items=[{"item": "Salsa Jar", "quantity": 10}],
                    unit="month", start_date="2026-12-01")
    assert made.status == "committed", made.text
    _, moved = b.run("set_item_price", price_list="Trade", item="Salsa Jar", rate="1.60")
    assert moved.status == "committed", moved.text
    _, due = b.run("make_due_invoices", date="2026-12-01")
    assert due.status == "committed", due.text
    with b.engine.connect() as conn:
        rates = [r[0] for r in conn.execute(text(
            "SELECT l.rate FROM sales_invoice_line l JOIN sales_invoice i ON i.company_id = l.company_id"
            " AND i.id = l.invoice_id WHERE i.company_id = :c"), {"c": b.company}).all()]
    assert rates == ["1.70"]


def test_the_card_of_a_customers_list_names_the_repeating_invoices_that_keep_their_price(engine):
    b = Books(engine)
    b.customer("Mercado")
    b.item("Salsa Jar", "2.00")
    _, out = b.run("set_item_price", price_list="Trade", item="Salsa Jar", rate="1.70")
    assert out.status == "committed", out.text
    _, made = b.run("create_recurring_invoice", customer="Mercado", items=[{"item": "Salsa Jar", "quantity": 10}],
                    unit="month", start_date="2026-12-01")
    assert made.status == "committed", made.text
    card = b.propose("set_customer_price_list", customer="Mercado", price_list="Trade")
    assert card.status == "card", card.text
    kept = [v for k, v in card.card["lines"] if k == "Keeps its price"]
    assert kept == [f"{made.data['number']}: Salsa Jar at 2.00; a repeating invoice keeps the rates it stored"]
    assert ("unit_price", "2.00") in [(a["kind"], a["value"]) for a in card.card["amounts"]]
    # off the list again, the stored 2.00 is the item's own rate: nothing to keep
    done = approvals.approve(b.engine, card.approval_id, card.digest)
    assert done.status == "committed", done.text
    again = b.propose("set_customer_price_list", customer="Mercado", clear=True)
    assert [v for k, v in again.card["lines"] if k == "Keeps its price"] == []


def test_the_card_of_a_customers_list_names_a_repeating_invoice_in_another_currency_with_its_own_currency(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-02")
    b = Books(engine)
    b.customer("Mercado")
    b.item("Salsa Jar", "2.00")
    _, out = b.run("set_item_price", price_list="Trade", item="Salsa Jar", rate="1.70")
    assert out.status == "committed", out.text
    _, fx = b.run("set_exchange_rate", currency="EUR", rate="1.1", date="2026-11-15")
    assert fx.status == "committed", fx.text
    numbers = []
    for rate in ("1.55", "1.70"):
        _, made = b.run("create_recurring_invoice", customer="Mercado", currency="EUR",
                        items=[{"item": "Salsa Jar", "quantity": 10, "rate": rate}],
                        unit="month", start_date="2026-12-01")
        assert made.status == "committed", made.text
        numbers.append(made.data["number"])
    card = b.propose("set_customer_price_list", customer="Mercado", price_list="Trade")
    assert card.status == "card", card.text
    kept = [v for k, v in card.card["lines"] if k == "Keeps its price"]
    assert kept == [f"{n}: Salsa Jar at {r} EUR; a repeating invoice keeps the rates it stored"
                    for n, r in zip(numbers, ("1.55", "1.70"))]
    figures = [(a["value"], a["currency"]) for a in card.card["amounts"] if a["kind"] == "unit_price"]
    assert figures == [("1.55", "EUR"), ("1.70", "EUR")]
