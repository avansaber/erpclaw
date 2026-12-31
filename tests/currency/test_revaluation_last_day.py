"""A revaluation counts what was posted on its last day.

An invoice of the very day of the run is in the balance that the card shows and the run revalues.
"""
from __future__ import annotations

import pytest

from erpclaw_core import door

from revaluation_books import CUSTOMER, approve, build, close


@pytest.fixture
def books(monkeypatch, tmp_path):
    eng, owner, invoice, bill = build(monkeypatch, tmp_path)
    try:
        yield eng, owner, monkeypatch
    finally:
        close(eng)


def test_an_invoice_of_the_last_day_is_in_the_balance_of_the_run(books):
    eng, owner, monkeypatch = books
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-30")
    approve(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "items": [{"item": "Gearbox", "quantity": "1", "rate": "100.00"}], "currency": "EUR",
        "date": "2026-11-30"})
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-10")
    card = door.act(eng, "revalue_open_balances", {"as_of": "2026-11-30"}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert "541.00 to 545.00" in rows[CUSTOMER], rows
