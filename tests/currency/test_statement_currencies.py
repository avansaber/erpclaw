"""A customer statement never adds two currencies.

Each figure of the statement is in the currency of its document. A customer
with documents in one currency gets one block in that currency, named. A
customer with documents in two currencies gets one block per currency, books
currency first, each named; no figure adds the two. Made-up books only.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-11-15"
DAY = "2026-11-05"
PAY_DAY = "2026-11-10"
CUSTOMER = "Berlin Dental"


def _play(eng, owner, action, fields, monkeypatch, day=DAY):
    monkeypatch.setenv("ERPCLAW_TODAY", day)
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _statement(eng, owner, monkeypatch, **fields):
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    out = door.act(eng, "get_customer_statement",
                   {"customer": CUSTOMER, "from": "2026-11-01", "to": TODAY, **fields}, owner)
    assert out["kind"] == "read", out
    return out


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
              {"name": "Statement Money Co", "currency": "USD", "fiscal_year_start_month": 1,
               "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"},
              monkeypatch, "2025-01-01")
        _play(eng, owner, "add_customer", {"name": CUSTOMER}, monkeypatch, "2025-01-01")
        _play(eng, owner, "add_item",
              {"name": "Checkup", "price": "50.00", "unit": "each", "kind": "service"},
              monkeypatch, "2025-01-01")
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _invoice(eng, owner, monkeypatch, quantity, rate, currency=None, fx=None, day=DAY):
    fields = {"customer": CUSTOMER,
              "items": [{"item": "Checkup", "quantity": quantity, "rate": rate}]}
    if currency is not None:
        fields["currency"] = currency
        fields["rate"] = fx
    return _play(eng, owner, "create_invoice", fields, monkeypatch, day)[1]["data"]["number"]


def _pay(eng, owner, monkeypatch, number, amount, fx=None, day=PAY_DAY):
    fields = {"invoice": number, "amount": amount}
    if fx is not None:
        fields["rate"] = fx
    return _play(eng, owner, "record_payment", fields, monkeypatch, day)[1]["data"]["number"]


def test_two_currencies_are_never_added(books, monkeypatch):
    """500.00 USD and 100.00 EUR invoiced: the review's example. On main the
    statement said "Invoiced 600.00" and "closing 600.00 USD"."""
    eng, owner = books
    usd = _invoice(eng, owner, monkeypatch, "10", "50.00")
    eur = _invoice(eng, owner, monkeypatch, "2", "50.00", "EUR", "1.1")
    out = _statement(eng, owner, monkeypatch)
    text = out["text"]
    assert "600.00" not in text, text
    assert text == (
        f"Statement for {CUSTOMER}, in 2 currencies. "
        f"USD: Opening 0.00 USD. 05 Nov 2026 {usd} 500.00. "
        "Invoiced 500.00, paid 0.00, closing 500.00 USD. "
        f"EUR: Opening 0.00 EUR. 05 Nov 2026 {eur} 100.00. "
        "Invoiced 100.00, paid 0.00, closing 100.00 EUR."), text
    data = out["data"]
    assert data["customer"] == CUSTOMER
    assert "closing" not in data and "invoiced" not in data, data
    assert [(g["currency"], g["opening"], g["invoiced"], g["paid"], g["closing"])
            for g in data["currencies"]] == [
        ("USD", "0.00", "500.00", "0.00", "500.00"),
        ("EUR", "0.00", "100.00", "0.00", "100.00")]
    assert [g["rows"] for g in data["currencies"]] == [
        [{"date": "2026-11-05", "number": usd, "amount": "500.00"}],
        [{"date": "2026-11-05", "number": eur, "amount": "100.00"}]]
    assert [(a["what"], a["of"], a["value"], a["currency"]) for a in out["amounts"]] == [
        ("amount", "opening", "0.00", "USD"), ("row", usd, "500.00", "USD"),
        ("amount", "invoiced", "500.00", "USD"), ("amount", "paid", "0.00", "USD"),
        ("total", CUSTOMER, "500.00", "USD"),
        ("amount", "opening", "0.00", "EUR"), ("row", eur, "100.00", "EUR"),
        ("amount", "invoiced", "100.00", "EUR"), ("amount", "paid", "0.00", "EUR"),
        ("total", CUSTOMER, "100.00", "EUR")]


def test_foreign_payment_is_taken_off_its_own_currency(books, monkeypatch):
    """A 40.00 EUR payment lowers the EUR balance only; on main it was taken off
    the one mixed balance as 40.00 USD."""
    eng, owner = books
    _invoice(eng, owner, monkeypatch, "1", "50.00")
    eur = _invoice(eng, owner, monkeypatch, "2", "50.00", "EUR", "1.1")
    pay = _pay(eng, owner, monkeypatch, eur, "40.00", "1.2")
    out = _statement(eng, owner, monkeypatch)
    text = out["text"]
    assert f"{pay} -40.00. Invoiced 100.00, paid 40.00, closing 60.00 EUR." in text, text
    assert "Invoiced 50.00, paid 0.00, closing 50.00 USD." in text, text
    groups = {g["currency"]: g for g in out["data"]["currencies"]}
    assert (groups["USD"]["closing"], groups["EUR"]["closing"]) == ("50.00", "60.00")
    assert groups["EUR"]["rows"][-1] == {"date": "2026-11-10", "number": pay, "amount": "-40.00"}


def test_opening_is_kept_per_currency(books, monkeypatch):
    """Documents before the from date open each currency's block on its own."""
    eng, owner = books
    _invoice(eng, owner, monkeypatch, "4", "50.00", day="2026-10-05")
    _invoice(eng, owner, monkeypatch, "3", "50.00", "EUR", "1.1", day="2026-10-06")
    _invoice(eng, owner, monkeypatch, "1", "50.00", "EUR", "1.1")
    out = _statement(eng, owner, monkeypatch)
    text = out["text"]
    assert "USD: Opening 200.00 USD. No items from 01 Nov 2026 to 15 Nov 2026." in text, text
    assert "EUR: Opening 150.00 EUR." in text and "closing 200.00 EUR." in text, text
    assert "350.00" not in text and "400.00" not in text, text


def test_one_foreign_currency_is_named_at_its_scale(books, monkeypatch):
    """A customer with only yen documents: the statement is in yen, at no
    decimal places, and never says USD. On main it said "10,000.00 USD"."""
    eng, owner = books
    number = _invoice(eng, owner, monkeypatch, "2", "5000", "JPY", "0.0065")
    out = _statement(eng, owner, monkeypatch)
    assert out["text"] == (
        f"Statement for {CUSTOMER}. Opening 0 JPY. 05 Nov 2026 {number} 10,000. "
        "Invoiced 10,000, paid 0, closing 10,000 JPY."), out["text"]
    data = out["data"]
    assert (data["currency"], data["opening"], data["invoiced"], data["paid"], data["closing"]) == (
        "JPY", "0", "10000", "0", "10000")
    assert {a["currency"] for a in out["amounts"]} == {"JPY"}


def test_home_only_statement_reads_as_before(books, monkeypatch):
    """Books money only: the text is as before, and the data names its currency."""
    eng, owner = books
    number = _invoice(eng, owner, monkeypatch, "10", "50.00")
    pay = _pay(eng, owner, monkeypatch, number, "200.00")
    out = _statement(eng, owner, monkeypatch)
    assert out["text"] == (
        f"Statement for {CUSTOMER}. Opening 0.00 USD. 05 Nov 2026 {number} 500.00. "
        f"10 Nov 2026 {pay} -200.00. Invoiced 500.00, paid 200.00, closing 300.00 USD."), out["text"]
    data = out["data"]
    assert (data["currency"], data["opening"], data["invoiced"], data["paid"], data["closing"]) == (
        "USD", "0.00", "500.00", "200.00", "300.00")
    assert "currencies" not in data
