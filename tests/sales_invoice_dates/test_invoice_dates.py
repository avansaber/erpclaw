"""An invoice takes the date and the due date the person gives. The checks run in one order: not in the future, not
before the books start, an open month, the due day not before the date, then the last stock movement (or, for an
order, the last delivery). The tax version, the number and the paper follow the date.

Made-up books in USD, company day 26 Oct 2026, books from 1 Jan 2025.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_sales import price_lists
from erpclaw_sales_documents import documents
from erpclaw_sales import tables as t
from erpclaw_stock import service as stock

from tests.sales_stock.sales_books import Books

D = Decimal
ITEMS = [{"item": "Salsa Jar", "quantity": 10}]


def _books(engine) -> Books:
    b = Books(engine, "Dates Co")
    b.customer("Mercado")
    with engine.begin() as conn:  # a service: it moves no stock
        b.ids["Salsa Jar"] = new_id()
        conn.execute(m.item.insert().values(id=b.ids["Salsa Jar"], company_id=b.company, name="Salsa Jar",
                                            unit="each", standard_rate="2.00", kind="service"))
    return b


def _stocked(engine) -> Books:
    b = _books(engine)
    b.warehouse("Main", default=True)
    b.item("Candle", "5.00", default_warehouse=b.ids["Main"])
    b.receive("Candle", "Main", "20", "3.00", date(2026, 10, 20))
    return b


def _refused(b: Books, **args):
    with pytest.raises(Refusal) as refusal:
        approvals.propose(b.engine, REGISTRY.contracts["create_invoice"], args, company_id=b.company)
    return refusal.value


def _made(b: Books, **args):
    card, out = b.run("create_invoice", **args)
    assert card.status == "card", card.text
    assert out.status == "committed", out.text
    return card, out


def _card(b: Books, **args):
    card = approvals.propose(b.engine, REGISTRY.contracts["create_invoice"], args, company_id=b.company)
    assert card.status == "card", card.text
    return card


def _row(b: Books, number: str) -> dict:
    with b.engine.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.company_id == b.company, t.invoice.c.number == number)).mappings().one())


def test_a_date_in_the_future_is_refused(engine):
    b = _books(engine)
    out = _refused(b, customer="Mercado", items=ITEMS, date="2026-10-27")
    assert out.message == "An invoice can't be dated in the future."


def test_a_date_before_the_books_start_is_refused_with_the_first_day(engine):
    b = _books(engine)
    out = _refused(b, customer="Mercado", items=ITEMS, date="2024-12-20")
    assert out.message == ("The books start on 01 Jan 2025; an invoice can't be dated before that day. "
                        "The first day that works is 01 Jan 2025.")


def test_a_closed_month_is_refused(engine):
    b = _books(engine)
    with b.engine.begin() as conn:
        conn.execute(update(m.fiscal_period).where(
            m.fiscal_period.c.company_id == b.company, m.fiscal_period.c.start_date <= date(2026, 9, 15),
            m.fiscal_period.c.end_date >= date(2026, 9, 15)).values(status="closed"))
    out = _refused(b, customer="Mercado", items=ITEMS, date="2026-09-15")
    assert out.code == "period_closed" and "2026-09-15" in out.message
    # the same invoice in the open month goes through
    _made(b, customer="Mercado", items=ITEMS, date="2026-10-02")


def test_a_due_day_before_the_date_is_refused_after_the_day_checks(engine):
    b = _books(engine)
    out = _refused(b, customer="Mercado", items=ITEMS, date="2026-10-10", due_date="2026-10-09")
    assert out.message == "The due date can't be before the invoice date."
    # the day is checked first: a future date wins over a bad due day
    out = _refused(b, customer="Mercado", items=ITEMS, date="2026-10-30", due_date="2026-10-01")
    assert out.message == "An invoice can't be dated in the future."
    # so does a date before the books start, and a closed month
    out = _refused(b, customer="Mercado", items=ITEMS, date="2024-12-20", due_date="2024-12-01")
    assert out.code == "before_books_start"
    with b.engine.begin() as conn:
        conn.execute(update(m.fiscal_period).where(
            m.fiscal_period.c.company_id == b.company, m.fiscal_period.c.start_date <= date(2026, 9, 15),
            m.fiscal_period.c.end_date >= date(2026, 9, 15)).values(status="closed"))
    out = _refused(b, customer="Mercado", items=ITEMS, date="2026-09-15", due_date="2026-09-01")
    assert out.code == "period_closed"


def test_a_date_before_the_last_stock_movement_names_the_item_and_the_first_day(engine):
    b = _stocked(engine)
    out = _refused(b, customer="Mercado", items=[{"item": "Salsa Jar", "quantity": 1},
                                                  {"item": "Candle", "quantity": 2}], date="2026-10-15")
    assert out.message == ("Candle last moved in stock on 20 Oct 2026. The first day that works for this invoice is "
                        "20 Oct 2026.")
    _, done = _made(b, customer="Mercado", items=[{"item": "Candle", "quantity": 2}], date="2026-10-20")
    assert _row(b, done.data["number"])["posting_date"] == date(2026, 10, 20)


def test_the_first_day_that_works_is_the_day_the_last_moved_item_moved(engine):
    b = _stocked(engine)
    b.item("Lamp", "9.00", default_warehouse=b.ids["Main"])
    b.receive("Lamp", "Main", "5", "4.00", date(2026, 10, 24))
    items = [{"item": "Candle", "quantity": 2}, {"item": "Lamp", "quantity": 1}]
    out = _refused(b, customer="Mercado", items=items, date="2026-10-15")
    assert out.message == ("Lamp last moved in stock on 24 Oct 2026. The first day that works for this invoice is "
                           "24 Oct 2026.")
    assert out.data["first_day"] == "2026-10-24"
    # the day it names gives a card, and the invoice
    _, done = _made(b, customer="Mercado", items=items, date=out.data["first_day"])
    assert _row(b, done.data["number"])["posting_date"] == date(2026, 10, 24)


def test_a_foreign_invoice_takes_the_exchange_rate_of_its_date(engine, monkeypatch):
    b = _books(engine)
    for day, rate in (("2026-09-01", "1.10"), ("2026-10-10", "1.20")):
        monkeypatch.setenv("ERPCLAW_TODAY", day)
        _, out = b.run("set_exchange_rate", currency="EUR", rate=rate, date=day)
        assert out.status == "committed", out.text
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-26")
    items = [{"item": "Salsa Jar", "quantity": 10, "rate": "2.00"}]
    _, old = _made(b, customer="Mercado", items=items, currency="EUR", date="2026-09-15")
    _, new = _made(b, customer="Mercado", items=items, currency="EUR")
    assert _row(b, old.data["number"])["rate"] == D("1.10")
    assert _row(b, new.data["number"])["rate"] == D("1.20")


def test_the_invoice_keeps_its_date_due_day_and_the_number_of_its_year(engine):
    b = _books(engine)
    _, first = _made(b, customer="Mercado", items=ITEMS)
    _, old = _made(b, customer="Mercado", items=ITEMS, date="2026-10-05", due_date="2026-11-04")
    row = _row(b, old.data["number"])
    assert (row["posting_date"], row["due_date"]) == (date(2026, 10, 5), date(2026, 11, 4))
    # numbers follow the order of making, not the date
    assert first.data["number"] == "INV-2026-00001" and old.data["number"] == "INV-2026-00002"
    # a date in the year before takes the series of that year
    _, last_year = _made(b, customer="Mercado", items=ITEMS, date="2025-12-30")
    assert last_year.data["number"] == "INV-2025-00001"


def test_the_card_names_a_past_date_and_a_due_day_that_is_past(engine):
    b = _books(engine)
    card = _card(b, customer="Mercado", items=ITEMS, date="2026-09-01")
    assert card.status == "card", card.text
    assert card.card["warnings"] == ["Date 1 Sep 2026, due 1 Oct 2026.", "The due date is already past."]
    today = _card(b, customer="Mercado", items=ITEMS)
    assert today.card["warnings"] == []
    kept = _card(b, customer="Mercado", items=ITEMS, date="2026-10-20")
    assert kept.card["warnings"] == ["Date 20 Oct 2026, due 19 Nov 2026."]
    # a day below 10 has no leading zero
    short = _card(b, customer="Mercado", items=ITEMS, date="2026-10-05", due_date="2026-11-04")
    assert short.card["warnings"] == ["Date 5 Oct 2026, due 4 Nov 2026."]


def test_the_tax_version_of_the_invoice_day_is_used(engine, monkeypatch):
    b = _books(engine)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-09-01")  # a new rate may start only after the day it is set
    for name, args in (("add_tax_rate", dict(name="VAT", kind="sale", rate="10")),
                       ("change_tax_rate", dict(tax="VAT", rate="20", start="2026-10-01"))):
        _, out = b.run(name, **args)
        assert out.status == "committed", out.text
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-26")
    lines = [{"item": "Salsa Jar", "quantity": 10, "taxes": ["VAT"]}]
    _, old = _made(b, customer="Mercado", items=lines, date="2026-09-15")
    _, new = _made(b, customer="Mercado", items=lines)
    assert old.data["total"] == "22.00"   # 20.00 and the 10 percent of that day
    assert new.data["total"] == "24.00"   # 20.00 and the 20 percent of today


def test_a_list_rate_changed_after_the_date_gives_the_warning_through_the_card(engine):
    b = _books(engine)
    for name, args in (("set_item_price", dict(price_list="Trade", item="Salsa Jar", rate="1.70")),
                       ("set_customer_price_list", dict(customer="Mercado", price_list="Trade"))):
        _, out = b.run(name, **args)
        assert out.status == "committed", out.text
    with b.engine.begin() as conn:
        conn.execute(t.item_price.update().where(t.item_price.c.company_id == b.company).values(
            updated_at=datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)))
    words = ("The Trade price of Salsa Jar changed on 10 Oct 2026. The books use the price of today, 1.70. "
             "Say the price if it was different.")
    before = _card(b, customer="Mercado", items=ITEMS, date="2026-10-05")
    assert words in before.card["warnings"]
    on_the_day = _card(b, customer="Mercado", items=ITEMS, date="2026-10-10")
    assert words not in on_the_day.card["warnings"]
    no_date = _card(b, customer="Mercado", items=ITEMS)
    assert words not in no_date.card["warnings"]
    said = _card(b, customer="Mercado", items=[{**ITEMS[0], "rate": "1.50"}], date="2026-10-05")
    assert words not in said.card["warnings"]
    _, made = _made(b, customer="Mercado", items=ITEMS, date="2026-10-05")
    assert made.data["total"] == "17.00"


def test_an_invoice_for_an_order_is_not_dated_before_its_last_delivery(engine):
    b = _stocked(engine)
    for name, args in (("create_sales_order", dict(customer="Mercado", items=[{"item": "Candle", "quantity": 4}])),):
        _, out = b.run(name, **args)
        assert out.status == "committed", out.text
        number = out.data["number"]
    _, out = b.run("deliver_order", order=number)
    assert out.status == "committed", out.text
    refused = _refused(b, customer="Mercado", order=number, date="2026-10-21")
    assert refused.message == (f"{number} was last delivered on 26 Oct 2026, and an invoice for it can't be dated "
                            "before that. The first day that works is 26 Oct 2026.")
    _, billed = _made(b, customer="Mercado", order=number, date="2026-10-26")
    assert billed.data["number"].startswith("INV-")


def test_the_paper_says_when_the_invoice_was_issued_if_that_is_not_its_date(engine):
    b = _books(engine)
    _, old = _made(b, customer="Mercado", items=ITEMS, date="2026-10-05", submit=False)
    _, same = _made(b, customer="Mercado", items=ITEMS, submit=False)
    with b.engine.connect() as conn:
        ctx = b.ctx(conn)
        paper = documents.get_invoice_document(ctx, documents.InvoiceDocument(invoice=old.data["number"]))
        plain = documents.get_invoice_document(ctx, documents.InvoiceDocument(invoice=same.data["number"]))
    assert "Issued 26 Oct 2026." in paper.text, paper.text
    assert "Issued" not in plain.text
