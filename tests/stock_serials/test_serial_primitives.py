"""The move primitives with serials, as the stock plugin's own documents call them: a receipt of a list of new
serials, one entry of quantity 1 for each; and a serial carried from one warehouse to another, issued at the source
by its number and received at the target at the value it left with."""
from decimal import Decimal

import pytest

from erpclaw_core import ledger
from erpclaw_core.common import Refusal, new_id
from erpclaw_stock import serials
from erpclaw_stock import service as stock

import serial_books as b
from conftest import file_books
from erpclaw_core.db import create_all
from erpclaw_core.setup import create_company


@pytest.fixture(autouse=True)
def today_is_the_books_day(monkeypatch):
    """These books move stock on b.DAY: that is their today, as no stock movement is dated after today."""
    monkeypatch.setenv("ERPCLAW_TODAY", b.DAY.isoformat())



MAIN = {"name": "Main Warehouse", "account": "@acct:inv"}
LEEDS = {"name": "Leeds", "account": "@acct:inv_raw"}


@pytest.fixture(params=["fifo", "moving_average"])
def books(engine, monkeypatch, request):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name=f"serial primitives {request.param}", method=request.param,
                                       warehouses={"@wh:main": MAIN, "@wh:leeds": LEEDS})
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    return b.make_books(engine, _case)


def _post(ctx, voucher_type, voucher_id, moves, **how):
    lines = [ledger.Line(ln["account"], debit=Decimal(ln["debit"]), credit=Decimal(ln["credit"]))
             for ln in stock.ledger_lines(ctx, moves, **how)]
    for mv in moves:
        stock._entry_id(ctx, mv, b.DAY, voucher_type, voucher_id)
    ledger.post(ctx, b.DAY, voucher_type, voucher_id, lines)


def receive_three(books) -> list:
    """P-101 to P-103 at 180.00 into Main Warehouse through the receipt primitive; the moves."""
    with books.engine.begin() as conn:
        ctx = books.ctx(conn)
        item, wh = books.sym("@item:pump"), books.sym("@wh:main")
        got = serials.receipt_numbers(ctx, item, "Pump", Decimal(3), first_serial="P-101", serial_count="3",
                                      create=True)
        moves = stock._receipt_moves(ctx, item, wh, "3", "180.00", b.DAY, lock=True, received=got, line_no=2)
        _post(ctx, "stock_receipt", new_id(), moves, srnb=True)
        return moves


def test_receipt_of_a_list_of_serials(books):
    moves = receive_three(books)
    assert [(mv.qty, mv.value, mv.line_no, mv.serial_number) for mv in moves] == [
        (Decimal(1), Decimal("180.00"), 2, "P-101"), (Decimal(1), Decimal("180.00"), 2, "P-102"),
        (Decimal(1), Decimal("180.00"), 2, "P-103")]
    head = b.heads_of(books, "@item:pump", "@wh:main")
    assert (head["qty"], head["value"]) == (Decimal(3), Decimal("540.00"))
    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        here = stock_numbers(ctx, books)
        assert sorted(here) == ["P-101", "P-102", "P-103"]
        assert serials.status(ctx, "p-103 ")["status"] == "on_hand"
    b.verify(books)


def stock_numbers(ctx, books, warehouse="@wh:main"):
    return [h["number"] for h in serials.on_hand(ctx, books.sym("@item:pump"), books.sym(warehouse)).values()]


def test_receipt_primitive_refuses_a_count_off_the_quantity(books):
    before = b.snapshot(books)
    with books.engine.begin() as conn:
        ctx = books.ctx(conn)
        got = serials.ReceiptSerials(["P-101", "P-102"], None)
        with pytest.raises(Refusal) as caught:
            stock._receipt_moves(ctx, books.sym("@item:pump"), books.sym("@wh:main"), "3", "180.00", b.DAY,
                                 lock=False, received=got)
    assert caught.value.code == "serial_count_mismatch"
    assert b.snapshot(books) == before


def test_receipt_primitive_without_serials_is_one_move(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name="serial primitives plain", method="fifo")
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    books = b.make_books(engine, _case, marked=False)
    with books.engine.begin() as conn:
        ctx = books.ctx(conn)
        moves = stock._receipt_moves(ctx, books.sym("@item:pump"), books.sym("@wh:main"), "3", "180.00", b.DAY,
                                     lock=True, line_no=4)
        _post(ctx, "stock_receipt", new_id(), moves, srnb=True)
    assert [(mv.qty, mv.value, mv.line_no, mv.serial_id) for mv in moves] == [
        (Decimal(3), Decimal("540.00"), 4, None)]
    b.verify(books)


def test_a_serial_carried_to_another_warehouse_is_on_hand_there(books):
    receive_three(books)
    with books.engine.begin() as conn:
        ctx = books.ctx(conn)
        item = books.sym("@item:pump")
        [out] = stock._issue_moves(ctx, [{"item": item, "warehouse": books.sym("@wh:main"), "qty": "1",
                                          "serial": "p-102"}], b.DAY, lock=True, sale=False)
        assert (out.qty, out.value, out.serial_number) == (Decimal(1), Decimal("180.00"), "P-102")
        carried = serials.ReceiptSerials([out.serial_number], [out.serial_id])
        [into] = stock._receipt_moves(ctx, item, books.sym("@wh:leeds"), "1", None, b.DAY, lock=True,
                                      value=out.value, received=carried)
        assert (into.qty, into.value, into.serial_id) == (Decimal(1), Decimal("180.00"), out.serial_id)
        _post(ctx, "stock_move", new_id(), [out, into], inventory_only=True)
    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        state = serials.status(ctx, "P-102")
        assert (state["status"], state["warehouse_id"]) == ("on_hand", books.sym("@wh:leeds"))
        assert sorted(stock_numbers(ctx, books)) == ["P-101", "P-103"]
        assert stock_numbers(ctx, books, "@wh:leeds") == ["P-102"]
    with pytest.raises(Refusal) as caught:
        receive_again(books, "P-102")
    assert caught.value.code == "serial_stock_on_hand"
    assert caught.value.message == "P-102 is already in stock in Leeds."
    b.verify(books)


def receive_again(books, number):
    with books.engine.begin() as conn:
        serials.receipt_numbers(books.ctx(conn), books.sym("@item:pump"), "Pump", Decimal(1), serial=number)
