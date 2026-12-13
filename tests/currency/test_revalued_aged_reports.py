"""Aged receivables and aged payables equal their ledger accounts on every date around a revaluation."""
from __future__ import annotations

from decimal import Decimal

import pytest

from erpclaw_core import door

from revaluation_books import CUSTOMER, SUPPLIER, account_balance, approve, build, close


@pytest.fixture
def revalued(monkeypatch, tmp_path):
    eng, owner, invoice, bill = build(monkeypatch, tmp_path)
    try:
        approve(eng, owner, "revalue_open_balances", {"as_of": "2026-11-30"})
        yield eng, owner
    finally:
        close(eng)


def _report(eng, owner, name, day):
    out = door.act(eng, "get_report", {"report": name, "as_of": day}, owner)
    assert out["kind"] == "read", out
    return out["data"]


def test_aged_reports_equal_the_ledger_on_every_date(revalued):
    eng, owner = revalued
    for day in ("2026-11-29", "2026-11-30", "2026-12-01", "2026-12-05"):
        owed = _report(eng, owner, "aged_receivables", day)
        metric = door.act(eng, "get_metric", {"metric": "receivables", "period": {
            "kind": "from_to", "start": "2026-11-01", "end": day}}, owner)
        assert Decimal(owed["total"]) == account_balance(eng, "1200", day), (day, owed)
        assert metric["kind"] == "read" and owed["total"] in metric["text"], (day, metric)
        due = _report(eng, owner, "aged_payables", day)
        assert Decimal(due["total"]) == -account_balance(eng, "2100", day), (day, due)
        rows = [(r["customer"], r["outstanding"]) for r in owed["rows"] if r.get("kind") == "revaluation"]
        bills = [(r["supplier"], r["outstanding"]) for r in due["rows"] if r.get("kind") == "revaluation"]
        if day == "2026-11-30":
            assert rows == [(CUSTOMER, "4.00")]
            assert bills == [(SUPPLIER, "8.00")]
        else:
            assert rows == [] and bills == [], day
