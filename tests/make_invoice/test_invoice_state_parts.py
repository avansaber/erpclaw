"""What stood against one invoice: its payments, credit notes, discounts and write-offs.

Through the planted maker's books: an invoice of 270.00 takes a payment by hand into 1100, a discount,
a credit note for the 30.00 line and a write-off of the rest. `sales.invoice_state`, by number and by
id, gives each sum and each document that made it.
"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import call_service

from make_books import Books, books, play  # books: the fixture


@pytest.fixture
def parts(books: Books, monkeypatch):
    books.customer("Acme Corporation", "billing@acme.example")
    books.item("Fitting Service", "90.00")
    books.opening_account()
    books.plant(monkeypatch)
    _, out = books.make([{
        "customer_id": books.ids["Acme Corporation"],
        "lines": [{"item_id": books.ids["Fitting Service"], "quantity": "2", "rate": "120.00"},
                  {"item_id": books.ids["Fitting Service"], "quantity": "1", "rate": "30.00"}]}])
    assert out.status == "committed", out.text
    number = out.data["numbers"][0]
    assert books.invoice(number)["total"] == 270
    _, paid = play(books.engine, books.owner, "record_payment",
                   {"invoice": number, "amount": "100.00", "method": "check", "account": "1100"},
                   None, monkeypatch)
    play(books.engine, books.owner, "apply_invoice_discount",
         {"invoice": number, "amount": "20.00"}, None, monkeypatch)
    _, credited = play(books.engine, books.owner, "create_credit_note",
                       {"invoice": number,
                        "items": [{"item": "Fitting Service", "quantity": "1", "line": 2}]},
                       None, monkeypatch)
    play(books.engine, books.owner, "write_off_invoice",
         {"invoice": number, "amount": "120.00"}, None, monkeypatch)
    return books, number, paid["data"]["number"], credited["data"]["number"]


def _state(books: Books, fields: dict) -> dict:
    with books.engine.connect() as conn:
        return call_service(company_ctx(conn, company_id=books.company),
                            "invoice_maker", "sales.invoice_state", fields)


def test_invoice_state_by_number_names_each_part(parts):
    books, number, payment_number, credit_number = parts
    inv = books.invoice(number)
    day = inv["posting_date"]
    assert isinstance(day, date)
    with books.engine.connect() as conn:
        bank_id = conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == books.company, m.account.c.number == "1100")).scalar_one()

    state = _state(books, {"number": number})

    assert state["number"] == number
    assert state["paid"] == "100.00"
    assert state["discounted"] == "20.00"
    assert state["credited"] == "30.00"
    assert state["written_off"] == "120.00"
    assert state["outstanding"] == "0.00"
    assert state["status"] == "written_off"
    assert state["payments"] == [{"number": payment_number, "date": day.isoformat(), "amount": "100.00",
                                  "currency": "USD", "rate": None, "account_id": bank_id,
                                  "account_number": "1100", "left": "100.00"}]
    assert (state["given_back"], state["refunds"]) == ("0.00", [])
    assert state["credit_notes"] == [{"number": credit_number, "date": day.isoformat(), "amount": "30.00"}]
    assert state["discounts"] == [{"date": day.isoformat(), "amount": "20.00"}]
    assert state["write_offs"] == [{"date": day.isoformat(), "amount": "120.00"}]


def test_invoice_state_by_id_gives_the_same_answer(parts):
    books, number, _, _ = parts
    by_number = _state(books, {"number": number})
    by_id = _state(books, {"invoice_id": books.invoice(number)["id"]})
    assert by_id == by_number


def test_invoice_state_takes_exactly_one_input(parts):
    books, number, _, _ = parts
    for fields in ({}, {"number": number, "invoice_id": books.invoice(number)["id"]}):
        with pytest.raises(Refusal) as exc:
            _state(books, fields)
        assert exc.value.code == "service_input", fields


def test_invoice_state_unknown_number(parts):
    books, _, _, _ = parts
    with pytest.raises(Refusal) as exc:
        _state(books, {"number": "INV-2026-09999"})
    assert exc.value.code == "invoice_unknown"
