"""The credit note's figures after the stock plan moved: a plain credit and one across two issues."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from erpclaw_sales import tables as t

from sales_return_books import deliver, figures, fresh, order

D = Decimal


def test_a_plain_credit_keeps_its_figures(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    _, invoiced = b.run("create_invoice", customer="Hooli",
                        items=[{"item": "Circuit Board", "quantity": "3", "rate": "45.00"}])
    assert invoiced.status == "committed", invoiced.text
    number = invoiced.data["number"]
    card, out = b.run("create_credit_note", invoice=number,
                      items=[{"item": "Circuit Board", "quantity": "1"}])
    assert card.status == "card", card.text
    assert figures(card)["Credit"] == ["45.00", "45.00"], card.card
    assert figures(card)["Back into stock"] == ["30.00"], card.card
    assert figures(card)["Total credit"] == ["45.00"], card.card
    assert out.data == {"number": "CN-2026-00001", "total": "45.00"}, out.text
    with b.engine.connect() as conn:
        cid = conn.execute(select(t.credit_note.c.id).where(
            t.credit_note.c.company_id == b.company, t.credit_note.c.number == "CN-2026-00001")).scalar_one()
        assert b.posting("sales_credit_note", cid) == sorted([
            ("1131", None, D("30.00"), D("0.00")), ("1200", "Hooli", D("0.00"), D("45.00")),
            ("4130", None, D("45.00"), D("0.00")), ("5100", None, D("0.00"), D("30.00"))])
    b.verify()


def test_a_credit_across_two_issues_costs_cumulatively(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    b = fresh(engine)
    number = order(b, qty="4")
    first = deliver(b, number, "Copper Wire", "2")
    second = deliver(b, number, "Copper Wire", "2")
    assert (first, second) == ("DN-2026-00001", "DN-2026-00002")
    _, invoiced = b.run("create_invoice", customer="Hooli", order=number)
    assert invoiced.status == "committed", invoiced.text
    card, out = b.run("create_credit_note", invoice=invoiced.data["number"],
                      items=[{"item": "Copper Wire", "quantity": "3"}])
    assert card.status == "card", card.text
    assert figures(card)["Back into stock"] == ["36.00", "18.00"], card.card
    assert figures(card)["Total credit"] == ["84.00"], card.card
    assert out.data["total"] == "84.00", out.text
    b.verify()
