"""The stock list names the serial numbers on hand of an item that carries them."""
import pytest

from erpclaw_stock import stock_views

import serial_books as b
from conftest import file_books
from erpclaw_core.db import create_all
from erpclaw_core.setup import create_company


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on b.DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", b.DAY.isoformat())


@pytest.fixture
def books(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name="serial stock list")
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    return b.make_books(engine, _case)


def test_the_stock_list_names_the_serial_numbers_on_hand(books):
    b.receive(books, "GR-2026-00001", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "3",
                                        "rate": "180.00", "first_serial": "P-101", "serial_count": "3"}])
    b.sell(books, "INV-2026-00007", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                      "serial": "P-102"}])
    with books.engine.connect() as conn:
        out = stock_views.list_stock(books.ctx(conn), stock_views.ListStock())
    first = out.text.splitlines()[0]
    assert first.endswith("; serial numbers P-101, P-103"), out.text
