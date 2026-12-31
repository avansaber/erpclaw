"""Serial receipts through the goods-in pair: three pumps at 180.00, each number on its own entry of quantity
1, and every refusal of a receipt line. Nothing is written when a line is refused."""
from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal
from erpclaw_stock import goods_in

import serial_books as b
import serial_consumer as trade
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
    _case = b.case(name=f"serial receipts {request.param}", method=request.param)
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    return b.make_books(engine, _case)


@pytest.fixture
def mabooks(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name="serial receipts ma", method="moving_average")
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    return b.make_books(engine, _case)


def preview(books, voucher, lines, when=b.DAY):
    with books.engine.begin() as conn:
        return goods_in.preview_receive(books.ctx(conn), goods_in.ReceiveInput(
            voucher_type=trade.RECEIPT_TYPE, voucher=voucher, posting_date=when,
            lines=[goods_in.ReceiveLineIn(**books.resolve(ln)) for ln in lines]))


def test_three_pumps_at_180_each(books):
    before = preview(books, "GR-2026-00001", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "3",
                                              "rate": "180.00", "first_serial": "P-101", "serial_count": "3"}])
    assert before["lines"] == [{"warehouse": books.sym("@wh:main"), "name": "Main Warehouse", "value": "540.00",
                                "currency": "USD",
                                "card_rows": [{"label": "Serials", "value": "3 unit: P-101 to P-103",
                                               "figures": [{"text": "3", "kind": "quantity"}]}]}]
    assert before["ledger_lines"] == [{"account": books.sym("@acct:inv"), "debit": "540.00", "credit": "0.00",
                                       "currency": "USD"}]
    out = b.receive(books, "GR-2026-00001", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "3",
                                              "rate": "180.00", "first_serial": "P-101", "serial_count": "3"}])
    assert out["lines"][0]["value"] == "540.00"
    assert len(out["entry_ids"]) == 3
    rows = b.entries_of(books, "GR-2026-00001")
    assert [(r["line_no"], r["qty"], r["direction"]) for r in rows] == [(1, Decimal(1), "in")] * 3
    assert sum((r["value"] for r in rows), Decimal(0)) == Decimal("540.00")
    assert [r["qty_after"] for r in rows] == [Decimal(1), Decimal(2), Decimal(3)]
    assert b.serial_numbers_of(books) == ["P-101", "P-102", "P-103"]
    head = b.heads_of(books, "@item:pump", "@wh:main")
    assert (head["qty"], head["value"], head["last_seq"]) == (Decimal(3), Decimal("540.00"), 3)
    b.verify(books)


def test_single_serial_receipt(mabooks):
    books = mabooks
    out = b.receive(books, "rc-1", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1", "rate": "180.00",
                                     "serial": "S-1"}])
    assert out["lines"][0]["card_rows"] == [{"label": "Serials", "value": "1 unit, serial S-1",
                                             "figures": [{"text": "1", "kind": "quantity"}]}]
    assert b.serial_numbers_of(books) == ["S-1"]
    b.verify(books)


def test_range_widths(mabooks):
    books = mabooks
    b.receive(books, "rc-w", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "3", "rate": "10.00",
                               "first_serial": "A-0099", "serial_count": "3"}])
    assert b.serial_numbers_of(books) == ["A-0099", "A-0100", "A-0101"]
    b.verify(books)


def test_receipt_without_a_serial_is_refused(mabooks):
    books = mabooks
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview(books, "rc-r", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "2", "rate": "5.00"}])
    assert caught.value.code == "serial_required"
    assert caught.value.message == "Pump is tracked by serial number: give the serial of each unit."
    assert b.snapshot(books) == before


def test_serial_on_an_untracked_item_is_refused(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name="serial untracked",
                                        items={"@item:pump": {"method": "moving_average"},
                                               "@item:widget": {"method": "moving_average"}})
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    books = b.make_books(engine, _case)
    with books.engine.begin() as conn:  # only the pump is marked; the widget is not
        assert books.sym("@item:widget")
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview(books, "rc-t", [{"item": "@item:widget", "warehouse": "@wh:main", "qty": "1", "rate": "5.00",
                                 "serial": "S-1"}])
    assert caught.value.code == "serial_not_tracked"
    assert caught.value.message == "Widget is not tracked by serial number, so it takes none (S-1)."
    assert b.snapshot(books) == before


def test_single_serial_with_quantity_above_one_is_refused(mabooks):
    books = mabooks
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview(books, "rc-q", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "2", "rate": "5.00",
                                 "serial": "S-1"}])
    assert caught.value.code == "serial_quantity"
    assert b.snapshot(books) == before


def test_count_against_quantity_is_refused(mabooks):
    books = mabooks
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview(books, "rc-m", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "2", "rate": "5.00",
                                 "first_serial": "P-101", "serial_count": "3"}])
    assert caught.value.code == "serial_count_mismatch"
    with pytest.raises(Refusal) as caught:
        preview(books, "rc-m", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "2", "rate": "5.00",
                                 "first_serial": "P-101"}])
    assert caught.value.code == "serial_count_mismatch"
    assert b.snapshot(books) == before


def test_first_serial_with_no_digits_is_refused(mabooks):
    books = mabooks
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview(books, "rc-b", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "2", "rate": "5.00",
                                 "first_serial": "PUMP", "serial_count": "2"}])
    assert caught.value.code == "serial_range_bad"
    assert b.snapshot(books) == before


def test_single_and_range_together_are_refused(mabooks):
    books = mabooks
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview(books, "rc-c", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1", "rate": "5.00",
                                 "serial": "S-1", "first_serial": "S-1", "serial_count": "1"}])
    assert caught.value.code == "serial_quantity"
    assert b.snapshot(books) == before


def test_number_on_hand_anywhere_is_refused(mabooks):
    books = mabooks
    b.receive(books, "rc-1", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1", "rate": "180.00",
                               "serial": "P-101"}])
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview(books, "rc-2", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1", "rate": "180.00",
                                 "serial": "p-101 "}])
    assert caught.value.code == "serial_stock_on_hand"
    assert caught.value.message == "P-101 is already in stock in Main Warehouse."
    assert b.snapshot(books) == before
    b.verify(books)


def test_one_number_twice_on_a_receipt_is_refused(mabooks):
    books = mabooks
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview(books, "rc-d", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1", "rate": "5.00",
                                 "serial": "S-1"},
                                {"item": "@item:pump", "warehouse": "@wh:main", "qty": "1", "rate": "5.00",
                                 "serial": "s-1"}])
    assert caught.value.code == "serial_stock_on_hand"
    assert b.snapshot(books) == before

