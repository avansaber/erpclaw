"""The answer of a revaluation says the net gain or loss: a gain and a loss are not added as if they were one kind.

The posting does not change: each difference posts on its own lines, as before.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

from revaluation_books import build, close, posting_lines

CUSTOMER = "Lindqvist Handel AB"
SUPPLIER = "Moselbahn Spedition"


def _approve(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch, tmp_path):
    """USD books, EUR at 1.10 from 1 Oct 2026: invoices of 100.00 and 200.00 EUR, 40.00 EUR paid on the first, and
    a bill of 50.00 EUR, all in October. Today is 2 Nov 2026."""
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-10")
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _approve(eng, owner, "set_up_company", {
            "name": "Net Words Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2025-01-01"})
        _approve(eng, owner, "add_customer", {"name": CUSTOMER})
        _approve(eng, owner, "add_supplier", {"name": SUPPLIER})
        _approve(eng, owner, "add_item", {"name": "Consulting", "price": "100.00", "kind": "service"})
        _approve(eng, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.10", "date": "2026-10-01"})
        first = _approve(eng, owner, "create_invoice", {
            "customer": CUSTOMER, "currency": "EUR",
            "items": [{"item": "Consulting", "quantity": "1", "rate": "100.00"}]})["data"]["number"]
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-10-31")
        _approve(eng, owner, "create_invoice", {
            "customer": CUSTOMER, "currency": "EUR",
            "items": [{"item": "Consulting", "quantity": "2", "rate": "100.00"}]})
        _approve(eng, owner, "record_bill", {
            "supplier": SUPPLIER, "currency": "EUR", "lines": [{"account": "Electricity", "amount": "50.00"}]})
        monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-02")
        yield eng, owner, first
    finally:
        drop_everything(eng)
        eng.dispose()


def _pay(eng, owner, invoice):
    return _approve(eng, owner, "record_payment", {
        "customer": CUSTOMER, "invoice": invoice, "amount": "40.00", "currency": "EUR", "rate": "1.10",
        "date": "2026-10-31"})["data"]["number"]


def _revalue(eng, owner):
    return _approve(eng, owner, "revalue_open_balances", {
        "as_of": "2026-10-31", "rates": [{"currency": "EUR", "rate": "1.20"}]})


def _unrealised(eng):
    return [line for line in posting_lines(eng, "currency_revaluation") if line[2] == "6820"]


def test_a_gain_and_a_smaller_loss_read_as_the_net_gain(books):
    eng, owner, first = books
    _pay(eng, owner, first)
    done = _revalue(eng, owner)
    number = done["data"]["number"]
    assert "a net gain of 21.00 USD" in done["text"], done["text"]
    assert "31.00" not in done["text"]
    assert done["text"].startswith(f"Revalued 2 balances as of 31 Oct 2026 ({number}), a net gain of 21.00 USD, ")
    assert done["data"]["net_gain"] == "21.00"
    assert [(a["what"], a["value"]) for a in done["amounts"]] == [("net_gain", "21.00")]
    # the posting is as before: the gain and the loss each on their own lines
    assert [(line[3], line[4]) for line in _unrealised(eng)] == [("credit 26.00", None), ("debit 5.00", None)]


def test_a_payment_undone_then_made_again_reads_the_same_net_gain(books):
    eng, owner, first = books
    paid = _pay(eng, owner, first)
    _approve(eng, owner, "reverse_payment", {"payment": paid, "date": "2026-10-31"})
    _pay(eng, owner, first)
    done = _revalue(eng, owner)
    assert "a net gain of 21.00 USD" in done["text"], done["text"]
    assert [(line[3], line[4]) for line in _unrealised(eng)] == [("credit 26.00", None), ("debit 5.00", None)]


def test_a_loss_bigger_than_the_gain_reads_as_a_net_loss(monkeypatch, tmp_path):
    eng, owner, _, _ = build(monkeypatch, tmp_path)
    try:
        done = _approve(eng, owner, "revalue_open_balances", {"as_of": "2026-11-30"})
        assert "a net loss of 4.00 USD" in done["text"], done["text"]
        assert "12.00" not in done["text"]
        assert done["data"]["net_gain"] == "-4.00"
        assert [(a["what"], a["value"]) for a in done["amounts"]] == [("net_loss", "4.00")]
    finally:
        close(eng)
