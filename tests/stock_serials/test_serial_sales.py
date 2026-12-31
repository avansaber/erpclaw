"""Serial sales through the issue service: one pump at its book cost, the sold and on-hand states, the
no-serial rest, and the warehouse that holds a number."""
from decimal import Decimal

import pytest

from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_stock import serials
from erpclaw_stock import service as stock
from erpclaw_stock.pass_through import refuse_unfilled

import serial_books as b
from conftest import file_books
from erpclaw_core.db import create_all
from erpclaw_core.setup import create_company


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on b.DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", b.DAY.isoformat())




@pytest.fixture(params=["fifo", "moving_average"])
def books(engine, monkeypatch, request):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name=f"serial sales {request.param}", method=request.param,
                                       warehouses={"@wh:main": {"name": "Main Warehouse", "account": "@acct:inv"},
                                                   "@wh:leeds": {"name": "Leeds", "account": "@acct:inv"}})
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    return b.make_books(engine, _case)


@pytest.fixture
def mabooks(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name="serial sales ma", method="moving_average",
                                       warehouses={"@wh:main": {"name": "Main Warehouse", "account": "@acct:inv"},
                                                   "@wh:leeds": {"name": "Leeds", "account": "@acct:inv"}})
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    return b.make_books(engine, _case)


def preview_issue(books, voucher, lines, when=b.DAY):
    with books.engine.begin() as conn:
        real = books.resolve(lines)
        for n, ln in enumerate(real, 1):
            refuse_unfilled(ln, ("serial",), line=n)
        return stock.preview_issue(books.ctx(conn), when, real)


def status_of(books, number):
    with books.engine.connect() as conn:
        return serials.status(books.ctx(conn), number)


def choose(books, item, qty, warehouse=None, serial=None):
    with books.engine.begin() as conn:
        return stock.choose_warehouse(books.ctx(conn), books.sym(item), qty,
                                      books.sym(warehouse) if warehouse else None, serial=serial)


def stocked(books):
    b.receive(books, "GR-2026-00001", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "3",
                                        "rate": "180.00", "first_serial": "P-101", "serial_count": "3"}])


def test_sale_of_p102_costs_180(books):
    stocked(books)
    before = preview_issue(books, "INV-2026-00007", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                                      "serial": "P-102"}])
    assert before["lines"] == [{"cost": "180.00", "currency": "USD",
                                "card_rows": [{"label": "Serial P-102", "value": "1 unit, serial P-102",
                                               "figures": [{"text": "1", "kind": "quantity"}]}]}]
    out = b.sell(books, "INV-2026-00007", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                            "serial": "P-102"}])
    assert out["lines"][0]["cost"] == "180.00"
    assert len(out["entry_ids"]) == 1
    rows = b.entries_of(books, "INV-2026-00007")
    assert [(r["direction"], r["qty"], r["value"]) for r in rows] == [("out", Decimal(1), Decimal("180.00"))]
    assert status_of(books, "P-102")["status"] == "sold"
    assert status_of(books, "P-101")["status"] == "on_hand"
    assert status_of(books, "P-101")["warehouse_id"] == books.sym("@wh:main")
    head = b.heads_of(books, "@item:pump", "@wh:main")
    assert (head["qty"], head["value"]) == (Decimal(2), Decimal("360.00"))
    b.verify(books)


def test_sold_number_is_never_received_again(mabooks):
    books = mabooks
    stocked(books)
    b.sell(books, "INV-2026-00007", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                      "serial": "P-102"}])
    before = b.snapshot(books)
    with books.engine.begin() as conn:
        from erpclaw_stock import goods_in
        with pytest.raises(Refusal) as caught:
            goods_in.preview_receive(books.ctx(conn), goods_in.ReceiveInput(
                voucher_type="serial_receipt", voucher="rc-2", posting_date=b.DAY, lines=[
                    goods_in.ReceiveLineIn(**books.resolve(
                        {"item": "@item:pump", "warehouse": "@wh:main", "qty": "1", "rate": "180.00",
                         "serial": "P-102"}))]))
    assert caught.value.code == "serial_sold"
    assert caught.value.message == "P-102 was sold on INV-2026-00007; a serial number is never used again."
    assert b.snapshot(books) == before
    b.verify(books)


def test_issue_with_quantity_above_one_is_refused(mabooks):
    books = mabooks
    stocked(books)
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview_issue(books, "INV-1", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "2",
                                        "serial": "P-102"}])
    assert caught.value.code == "serial_quantity"
    assert b.snapshot(books) == before


def test_issue_of_a_sold_number_names_the_sale(mabooks):
    books = mabooks
    stocked(books)
    b.sell(books, "INV-2026-00007", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                      "serial": "P-102"}])
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview_issue(books, "INV-2", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                        "serial": "P-102"}])
    assert caught.value.code == "serial_not_on_hand"
    assert caught.value.message == "P-102 is not in stock in Main Warehouse; it was sold on INV-2026-00007."
    assert b.snapshot(books) == before


def test_issue_from_the_wrong_warehouse_names_where_it_is(mabooks):
    books = mabooks
    stocked(books)
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview_issue(books, "INV-3", [{"item": "@item:pump", "warehouse": "@wh:leeds", "qty": "1",
                                        "serial": "P-102"}])
    assert caught.value.code == "serial_not_on_hand"
    assert caught.value.message == "P-102 is not in stock in Leeds; it is in Main Warehouse."
    assert b.snapshot(books) == before


def test_issue_of_a_never_received_number(mabooks):
    books = mabooks
    stocked(books)
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview_issue(books, "INV-4", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                        "serial": "P-999"}])
    assert caught.value.code == "serial_not_on_hand"
    assert "no unit with that number was received" in caught.value.message
    assert b.snapshot(books) == before


def test_issue_without_a_serial_takes_only_the_rest(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name="serial rest", method="moving_average")
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    books = b.make_books(engine, _case, marked=False)
    b.receive(books, "rc-old", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "5", "rate": "10.00"}])
    with books.engine.begin() as conn:  # the item card refuses this mark with stock on hand; older books hold it
        conn.execute(m.item.update().where(m.item.c.company_id == books.company,
                                           m.item.c.id == books.sym("@item:pump")).values(serial_tracked=True))
    b.receive(books, "rc-new", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "2", "rate": "10.00",
                                 "first_serial": "P-101", "serial_count": "2"}])
    out = b.sell(books, "INV-1", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "5"}])
    assert out["lines"][0] == {"cost": "50.00", "currency": "USD"}
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview_issue(books, "INV-2", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1"}])
    assert caught.value.code == "serial_required"
    assert b.snapshot(books) == before
    named = b.sell(books, "INV-3", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                     "serial": "P-101"}])
    assert named["lines"][0]["cost"] == "10.00"
    b.verify(books)


def test_one_number_twice_on_a_document_is_refused(mabooks):
    books = mabooks
    stocked(books)
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview_issue(books, "INV-5", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                        "serial": "P-101"},
                                       {"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                        "serial": "P-101"}])
    assert caught.value.code == "serial_not_on_hand"
    assert b.snapshot(books) == before


def test_choose_warehouse_finds_the_number(mabooks):
    books = mabooks
    stocked(books)
    out = choose(books, "@item:pump", "1", serial="P-102")
    assert out == {"chosen": {"warehouse": books.sym("@wh:main"), "qty": "1", "why": "serial"}}
    named = choose(books, "@item:pump", "1", warehouse="@wh:main", serial="P-102")
    assert named == {"chosen": {"warehouse": books.sym("@wh:main"), "qty": "1"}}
    with pytest.raises(Refusal) as caught:
        choose(books, "@item:pump", "1", warehouse="@wh:leeds", serial="P-102")
    assert caught.value.code == "serial_not_on_hand"
    b.sell(books, "INV-2026-00007", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                      "serial": "P-102"}])
    with pytest.raises(Refusal) as caught:
        choose(books, "@item:pump", "1", serial="P-102")
    assert caught.value.code == "serial_not_on_hand"
    assert caught.value.message == "P-102 is not in stock; it was sold on INV-2026-00007."
    b.verify(books)


def test_serial_on_an_untracked_issue_is_refused(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name="serial untracked issue", method="moving_average",
                                        items={"@item:pump": {"method": "moving_average"},
                                               "@item:widget": {"method": "moving_average"}})
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    books = b.make_books(engine, _case)
    b.receive(books, "rc-1", [{"item": "@item:widget", "warehouse": "@wh:main", "qty": "2", "rate": "5.00"}])
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview_issue(books, "INV-1", [{"item": "@item:widget", "warehouse": "@wh:main", "qty": "1",
                                        "serial": "S-1"}])
    assert caught.value.code == "serial_not_tracked"
    assert b.snapshot(books) == before
