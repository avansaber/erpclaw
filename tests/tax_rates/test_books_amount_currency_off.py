"""A foreign figure in books money is one multiplication and one rounding, held once in core.

The tax report turns a foreign invoice's tax into books money itself: it may not call the currency app,
which can be off. Core's `books_amount` is that one conversion, so the report and the postings agree
whether `currency` is on or off.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core import door
from erpclaw_core.money import MoneyError, books_amount
from erpclaw_core.plugins import disable_plugin

INVOICE_DAY = "2026-11-05"
TODAY = "2026-11-15"


def _owed(eng, owner) -> dict:
    out = door.act(eng, "get_metric", {"metric": "tax_owed"}, owner)
    assert out["kind"] == "read", out
    return out


def test_the_tax_report_converts_with_currency_off(engine, monkeypatch, tmp_path):
    """Test 16: a euro invoice's tax reads the same books figure with `currency` on and off, and that figure is
    `books_amount` of the stored foreign tax at the invoice's rate."""
    replay = tmp_path / "replay_empty"
    (replay / "api.frankfurter.dev").mkdir(parents=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(replay))
    monkeypatch.setenv("ERPCLAW_TODAY", INVOICE_DAY)
    owner = door.person(engine)
    card = door.act(engine, "add_tax_rate", {"name": "VAT", "kind": "sale", "rate": "20"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(engine, "create_invoice", {
        "customer": "Acme Corporation",
        "items": [{"item": "Copper Wire", "quantity": "1", "rate": "270.00", "taxes": ["VAT"]}],
        "currency": "EUR", "rate": "1.1"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)

    tax, base, rate = Decimal("54.00"), Decimal("270.00"), Decimal("1.1")
    assert books_amount(tax, rate, "USD") == Decimal("59.40")
    assert books_amount(base, rate, "USD") == Decimal("297.00")
    on = _owed(engine, owner)
    assert on["data"]["value"] == str(books_amount(tax, rate, "USD")), on
    assert f"collected 59.40 on base {books_amount(base, rate, 'USD')}" in on["text"], on["text"]

    with engine.begin() as conn:
        disable_plugin(conn, "currency")
    off = _owed(engine, owner)
    assert (off["data"]["value"], off["text"]) == (on["data"]["value"], on["text"]), off


@pytest.mark.parametrize(("amount", "rate", "currency", "books"), [
    (Decimal("0.05"), Decimal("0.1"), "USD", Decimal("0.01")),    # half a cent rounds up
    (Decimal("-0.05"), Decimal("0.1"), "USD", Decimal("-0.01")),  # and away from zero below it
    (Decimal("10.50"), Decimal("150"), "JPY", Decimal("1575")),   # a currency with no minor unit
    (Decimal("1.2345"), Decimal("1"), "KWD", Decimal("1.235")),   # three minor units
    ("12.34", "1.5", "USD", Decimal("18.51")),                    # exact text is an amount too
])
def test_books_amount_is_one_multiplication_and_one_rounding(amount, rate, currency, books):
    """Test 16, its edges: round half up at the books currency's scale; a float is never an amount."""
    assert books_amount(amount, rate, currency) == books
    with pytest.raises(MoneyError):
        books_amount(1.5, rate, currency)
