"""A deposit on a quote for stock items moves no stock; the final invoice issues the goods once.

The deposit is one account line, never the quote's item lines, so it neither issues the goods nor costs them. The
conversion issues them, and its posting carries the cost of goods sold beside the deduction. Stock-backed books
(Copper Wire kept in Main, ten on hand at 20.00), with 2160 Customer Deposits added through its card.
"""
from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from erpclaw_sales import tables as t
from conftest import file_books


TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "sales_stock"))

from sales_books import Books  # noqa: E402

D = Decimal


@pytest.fixture
def stocked(engine):
    """Copper Wire kept in Main, ten on hand at 20.00, and the deposit account 2160."""
    engine = file_books(engine)
    b = Books(engine, "Deposit Stock Co")
    b.warehouse("Main", b.stock_account("1131", "Raw Materials"), default=True)
    b.customer("Acme Corporation")
    b.item("Copper Wire", "28.00")
    b.receive("Copper Wire", "Main", "10", "20.00", date(2026, 1, 1))
    _, added = b.run("add_account", name="Customer Deposits", parent="2000", number="2160")
    assert added.status == "committed", added.text
    return b


def _invoice(b: Books, number: str) -> dict:
    with b.engine.connect() as conn:
        return dict(conn.execute(select(t.invoice).where(
            t.invoice.c.company_id == b.company, t.invoice.c.number == number)).mappings().one())


# 20. the deposit moves no stock; the final issues five once and costs them
def test_a_deposit_moves_no_stock(stocked):
    b = stocked
    _, quoted = b.run("create_estimate", customer="Acme Corporation",
                      items=[{"item": "Copper Wire", "quantity": "5"}])
    assert quoted.status == "committed", quoted.text
    number = quoted.data["number"]

    _, asked = b.run("request_deposit", estimate=number, percent="20", account="2160")
    assert asked.status == "committed", asked.text
    held = _invoice(b, asked.data["number"])
    assert held["total"] == D("28.00")
    assert b.stock_rows(held["id"]) == []
    assert b.head("Copper Wire", "Main") == (D("10"), D("200.00"))
    assert b.posting("sales_invoice", held["id"]) == [
        ("1200", "Acme Corporation", D("28.00"), D("0")),
        ("2160", None, D("0"), D("28.00"))]

    _, converted = b.run("convert_estimate", estimate=number)
    assert converted.status == "committed", converted.text
    final = _invoice(b, converted.data["number"])
    assert final["total"] == D("112.00")
    assert b.stock_rows(final["id"]) == [("out", "Main", D("5"), D("100.00"))]
    assert b.head("Copper Wire", "Main") == (D("5"), D("100.00"))
    assert b.posting("sales_invoice", final["id"]) == [
        ("1131", None, D("0"), D("100.00")),
        ("1200", "Acme Corporation", D("112.00"), D("0")),
        ("2160", None, D("28.00"), D("0")),
        ("4100", None, D("0"), D("140.00")),
        ("5100", None, D("100.00"), D("0"))]
    b.verify()
