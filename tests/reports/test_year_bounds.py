"""A period year outside 1 to 9999 refuses, never crashes.

get_metric and list_transactions refuse with bad_period; get_report refuses
with invalid_period (its shared period resolver converts the code). A balance
report with an as_of date in year 1 on April-start books also refuses instead
of crashing in fiscal_year_bounds.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import door
from erpclaw_core.db import mark_demo
from erpclaw_core.setup import create_company


@pytest.fixture
def books():
    eng = empty_books()
    try:
        create_company(eng, "Test Co")
        mark_demo(eng)
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def books_april():
    eng = empty_books()
    try:
        create_company(eng, "April Co", fy_start_month=4)
        mark_demo(eng)
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _owner(eng):
    return door.person(eng)


@pytest.mark.parametrize("year", [20226, 0])
def test_get_metric_year_out_of_range_refuses_bad_period(books, year):
    out = door.act(books, "get_metric",
                   {"metric": "sales", "period": {"kind": "year", "year": year}},
                   _owner(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "bad_period", out
    assert str(year) in out["text"], out


@pytest.mark.parametrize("year", [20226, 0])
def test_get_report_year_out_of_range_refuses_invalid_period(books, year):
    out = door.act(books, "get_report",
                   {"report": "profit_and_loss", "period": {"kind": "year", "year": year}},
                   _owner(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "invalid_period", out
    assert str(year) in out["text"], out


@pytest.mark.parametrize("year", [20226, 0])
def test_list_transactions_year_out_of_range_refuses_bad_period(books, year):
    out = door.act(books, "list_transactions",
                   {"period": {"kind": "year", "year": year}},
                   _owner(books))
    assert out["kind"] == "refusal", out
    assert out["code"] == "bad_period", out
    assert str(year) in out["text"], out


def test_balance_report_as_of_year_1_on_april_books_refuses(books_april):
    out = door.act(books_april, "get_report",
                   {"report": "balance_sheet", "as_of": "0001-01-15"},
                   _owner(books_april))
    assert out["kind"] == "refusal", out
    # Builders call fiscal_year_bounds directly, so the code stays bad_period.
    assert out["code"] == "bad_period", out
