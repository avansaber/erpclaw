"""An emailed invoice states its figures in the invoice's currency.

email_invoice on a foreign invoice: the card's Email body and the queued
message show every figure at the invoice currency's scale and name that
currency on the total. The card records only books-money figures as its
amounts (as every foreign card row does), so no foreign figure is recorded as
books money. A home invoice emails as before. Made-up books only.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m

TODAY = "2026-11-15"
COMPANY = "Email Money Co"
CUSTOMER = "Berlin Dental"
TO = "ap@berlin.example"


def _play(eng, owner, action, fields, monkeypatch, day=TODAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", "2025-01-01")
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company",
              {"name": COMPANY, "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_customer", {"name": CUSTOMER, "email": TO}, monkeypatch, "2025-01-01")
        _play(eng, owner, "add_item",
              {"name": "Checkup", "price": "50.00", "unit": "each", "kind": "service"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "switch_on_plugin", {"plugin": "email"}, monkeypatch, "2025-01-01")
        _play(eng, owner, "update_email_sender",
              {"from_address": "books@money.example", "display_name": "Money Books",
               "smtp_host": "smtp.example", "port": 587, "security": "starttls",
               "username": "books", "reply_to": "reply@money.example"},
              monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _invoice(eng, owner, monkeypatch, rate, currency=None, fx=None):
    fields = {"customer": CUSTOMER, "items": [{"item": "Checkup", "quantity": "2", "rate": rate}]}
    if currency is not None:
        fields["currency"] = currency
        fields["rate"] = fx
    return _play(eng, owner, "create_invoice", fields, monkeypatch)[1]["data"]["number"]


def _email(eng, owner, monkeypatch, number):
    card, posted = _play(eng, owner, "email_invoice", {"invoice": number}, monkeypatch)
    assert posted["text"] == f"Queued invoice {number} to {TO}."
    body = [(r["value"], r["amounts"]) for r in card["rows"] if r["label"] == "Email body"]
    with eng.connect() as conn:
        queued = conn.execute(select(m.outbox.c.body)).scalars().all()
    assert len(queued) == 1, queued
    return card, body, queued[0]


@pytest.mark.parametrize("currency, fx, rate, line, total", [
    ("EUR", "1.1", "50.00", "  2 x Checkup @ 50.00 = 100.00", "Total: 100.00 EUR"),
    ("KWD", "3.25", "50.125", "  2 x Checkup @ 50.125 = 100.250", "Total: 100.250 KWD"),
    ("JPY", "0.0065", "5000", "  2 x Checkup @ 5,000 = 10,000", "Total: 10,000 JPY"),
])
def test_foreign_invoice_email_is_in_its_currency(books, monkeypatch, currency, fx, rate, line, total):
    """On main a 100.00 EUR invoice emailed "Total: 100.00 USD", and the card
    recorded 100.00 as books money."""
    eng, owner = books
    number = _invoice(eng, owner, monkeypatch, rate, currency, fx)
    card, body, message = _email(eng, owner, monkeypatch, number)
    assert card["currency"] == "USD"
    values = [v for v, _ in body]
    assert line in values and total in values, values
    assert not any("USD" in v for v in values), values
    # a foreign figure is never recorded as a books-money amount
    assert all(amounts == [] for _, amounts in body), body
    assert line in message.split("\n") and total in message.split("\n"), message
    assert "USD" not in message, message
    assert message == "\n".join(values)


def test_create_invoice_with_email_names_the_invoice_currency(books, monkeypatch):
    eng, owner = books
    card, _ = _play(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Checkup", "quantity": "2", "rate": "50.00"}],
        "currency": "EUR", "rate": "1.1", "email": True}, monkeypatch)
    body = [r["value"] for r in card["rows"] if r["label"] == "Email body"]
    assert "Total: 100.00 EUR" in body, body
    with eng.connect() as conn:
        message = conn.execute(select(m.outbox.c.body)).scalar_one()
    assert "Total: 100.00 EUR" in message.split("\n"), message


def test_home_invoice_email_reads_as_before(books, monkeypatch):
    eng, owner = books
    number = _invoice(eng, owner, monkeypatch, "28.00")
    card, body, message = _email(eng, owner, monkeypatch, number)
    assert ("  2 x Checkup @ 28.00 = 56.00", ["28.00", "56.00"]) in body, body
    assert ("Total: 56.00 USD", ["56.00"]) in body, body
    assert message == "\n".join(v for v, _ in body)
    assert message.split("\n")[-1] == f"Thank you, {COMPANY}"
