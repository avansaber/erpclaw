"""Serial figures at the money scales of JPY and KWD: three pumps received, one sold, and the states agree."""
from decimal import Decimal

import pytest

from erpclaw_stock import serials

import serial_books as b
from conftest import file_books
from erpclaw_core.db import create_all
from erpclaw_core.setup import create_company


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on b.DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", b.DAY.isoformat())




@pytest.fixture(params=["JPY", "KWD"])
def books(engine, monkeypatch, request):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name=f"serial money {request.param}", currency=request.param,
                                       method="moving_average")
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    return b.make_books(engine, _case)


def money(value: str, currency: str) -> Decimal:
    from erpclaw_core.money import quantize

    return quantize(Decimal(value), currency)


def test_three_pumps_and_one_sale(books):
    currency = books.case["books"]["currency"]
    out = b.receive(books, "GR-2026-00001", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "3",
                                              "rate": "180.00", "first_serial": "P-101", "serial_count": "3"}])
    total = money("540.00", currency)
    assert out["lines"][0]["value"] == format(total, "f")
    assert out["ledger_lines"] == [{"account": books.sym("@acct:inv"), "debit": format(total, "f"),
                                    "credit": format(money("0", currency), "f"), "currency": currency}]
    sold = b.sell(books, "INV-2026-00007", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                             "serial": "P-102"}])
    assert sold["lines"][0]["cost"] == format(money("180.00", currency), "f")
    rows = b.entries_of(books, "GR-2026-00001")
    assert sum((r["value"] for r in rows), Decimal(0)) == total
    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        assert serials.status(ctx, "P-102")["status"] == "sold"
        assert serials.status(ctx, "P-101")["status"] == "on_hand"
    head = b.heads_of(books, "@item:pump", "@wh:main")
    assert (head["qty"], head["value"]) == (Decimal(2), total - money("180.00", currency))
    out = b.credit(books, "CN-2026-00001", "INV-2026-00007", 1, "1", serial="P-102")
    assert out["cost"] == format(money("180.00", currency), "f")
    out = b.sendback(books, "SB-1", "GR-2026-00001", 1, "1", serial="P-101")
    assert out["cost"] == format(money("180.00", currency), "f")
    assert out["receipt_cost"] == format(money("180.00", currency), "f")
    b.verify(books)
