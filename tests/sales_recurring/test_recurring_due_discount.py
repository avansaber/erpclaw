"""The due run of recurring invoices with a stored discount: a percent and a fixed amount."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import door

DAY = "2026-12-01"


def _play(eng, owner, action, fields, monkeypatch, day):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _invoice_total(eng, number):
    from erpclaw_sales import tables as t

    with eng.connect() as conn:
        return conn.execute(select(t.invoice.c.total).where(t.invoice.c.number == number)).scalar_one()


def _schedule(eng, owner, monkeypatch, rate, discount):
    _, posted = _play(eng, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "1", "rate": rate}],
                       "unit": "month", "start_date": DAY, **discount}, monkeypatch, "2026-11-15")
    return posted["data"]["number"]


def test_percent_schedule_due_today_makes_its_invoice(engine, monkeypatch):
    owner = door.person(engine)
    number = _schedule(engine, owner, monkeypatch, "200.00", {"discount_percent": "10"})
    card, made = _play(engine, owner, "make_due_invoices", {}, monkeypatch, DAY)
    rows = made["data"]["invoices"]
    assert [r["schedule"] for r in rows] == [number]
    assert _invoice_total(engine, rows[0]["invoice"]) == Decimal("180.00")
    assert [Decimal(r["amounts"][0]) for r in card["rows"] if r["label"] == "Invoice"] == [Decimal("180.00")]


def test_one_due_card_makes_a_percent_and_an_amount_schedule(engine, monkeypatch):
    owner = door.person(engine)
    by_percent = _schedule(engine, owner, monkeypatch, "200.00", {"discount_percent": "10"})
    by_amount = _schedule(engine, owner, monkeypatch, "100.00", {"discount_amount": "15.00"})
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    listed = door.act(engine, "list_due_invoices", {}, owner)
    assert listed["kind"] == "read", listed
    shown = {r["number"]: Decimal(r["total"]) for r in listed["data"]["rows"]}
    assert shown == {by_percent: Decimal("180.00"), by_amount: Decimal("85.00")}
    card, made = _play(engine, owner, "make_due_invoices", {}, monkeypatch, DAY)
    totals = {r["schedule"]: _invoice_total(engine, r["invoice"]) for r in made["data"]["invoices"]}
    assert totals == {by_percent: Decimal("180.00"), by_amount: Decimal("85.00")}
    # the card that was approved shows, for each schedule, the figure the commit made
    shown_on_card = {r["value"].split(" ")[0]: Decimal(r["amounts"][0])
                     for r in card["rows"] if r["label"] == "Invoice"}
    assert shown_on_card == totals
    receivable = sorted(Decimal(b["amount"]) for b in card["books"] if b["text"].startswith("Accounts Receivable"))
    assert receivable == sorted(totals.values())


def test_new_lines_keep_the_percent_and_the_due_run_agrees(engine, monkeypatch):
    owner = door.person(engine)
    number = _schedule(engine, owner, monkeypatch, "200.00", {"discount_percent": "10"})
    changed_card, changed = _play(engine, owner, "change_recurring_invoice",
                                  {"recurring": number,
                                   "items": [{"item": "Copper Wire", "quantity": "1", "rate": "250.00"}]},
                                  monkeypatch, "2026-11-20")
    assert Decimal(changed["data"]["total"]) == Decimal("225.00")
    card, made = _play(engine, owner, "make_due_invoices", {}, monkeypatch, DAY)
    rows = made["data"]["invoices"]
    assert [r["schedule"] for r in rows] == [number]
    assert _invoice_total(engine, rows[0]["invoice"]) == Decimal("225.00")
    assert [Decimal(r["amounts"][0]) for r in card["rows"] if r["label"] == "Invoice"] == [Decimal("225.00")]


def test_foreign_percent_schedule_due_run(engine, monkeypatch):
    owner = door.person(engine)
    _play(engine, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.1", "date": DAY}, monkeypatch, DAY)
    _, posted = _play(engine, owner, "create_recurring_invoice",
                      {"customer": "Hooli", "items": [{"item": "Copper Wire", "quantity": "2", "rate": "50.00"}],
                       "currency": "EUR", "discount_percent": "10", "unit": "month", "start_date": DAY},
                      monkeypatch, DAY)
    number = posted["data"]["number"]
    card, made = _play(engine, owner, "make_due_invoices", {}, monkeypatch, DAY)
    rows = made["data"]["invoices"]
    assert [r["schedule"] for r in rows] == [number]
    assert _invoice_total(engine, rows[0]["invoice"]) == Decimal("90.00")
    books = [b["text"] for b in card["books"]]
    assert "Accounts Receivable (Hooli) +90.00 EUR = 99.00 USD" in books
    assert "Sales +90.00 EUR = 99.00 USD" in books
