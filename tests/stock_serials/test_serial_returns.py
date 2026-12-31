"""Serial returns and reversals: a customer return puts a sold number back on hand, an invoice's reversal
brings it back, a supplier return takes it out, and a number that left by write-off or supplier return is never
received again. The goods-receipt read carries each entry line's number."""
from datetime import date
from decimal import Decimal

import pytest

from erpclaw_core import approvals, ledger
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import goods_receipts, serials
from erpclaw_stock import service as stock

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
    _case = b.case(name=f"serial returns {request.param}", method=request.param)
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    return b.make_books(engine, _case)


@pytest.fixture
def mabooks(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name="serial returns ma", method="moving_average")
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    return b.make_books(engine, _case)


def stocked(books):
    b.receive(books, "GR-2026-00001", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "3",
                                        "rate": "180.00", "first_serial": "P-101", "serial_count": "3"}])
    b.sell(books, "INV-2026-00007", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                      "serial": "P-102"}])


def status_of(books, number):
    with books.engine.connect() as conn:
        return serials.status(books.ctx(conn), number)


def test_credit_note_return_puts_p102_back_and_a_second_sale_works(books):
    stocked(books)
    out = b.credit(books, "CN-2026-00001", "INV-2026-00007", 1, "1", serial="P-102")
    assert out["cost"] == "180.00"
    assert status_of(books, "P-102")["status"] == "on_hand"
    again = b.sell(books, "INV-2026-00008", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                              "serial": "P-102"}])
    assert again["lines"][0]["cost"] == "180.00"
    assert status_of(books, "P-102")["status"] == "sold"
    b.verify(books)


def test_invoice_reversal_brings_the_number_back(books):
    stocked(books)
    b.cancel_sale(books, "INV-2026-00007")
    assert status_of(books, "P-102")["status"] == "on_hand"
    out = b.sell(books, "INV-2026-00008", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                            "serial": "P-102"}])
    assert out["lines"][0]["cost"] == "180.00"
    b.verify(books)


def test_return_of_a_number_the_line_never_issued_is_refused(mabooks):
    books = mabooks
    stocked(books)
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        b.credit(books, "CN-1", "INV-2026-00007", 1, "1", serial="P-103")
    assert caught.value.code == "serial_not_on_line"
    assert caught.value.message == "P-103 was not issued on line 1 of INV-2026-00007."
    assert b.snapshot(books) == before


def test_return_without_a_serial_names_the_line_numbers(mabooks):
    books = mabooks
    stocked(books)
    before = b.snapshot(books)
    with books.engine.begin() as conn:
        with pytest.raises(Refusal) as caught:
            stock.preview_return(books.ctx(conn), b.DAY, "INV-2026-00007", 1, "1")
    assert caught.value.code == "serial_required"
    assert caught.value.data["choices"] == [{"label": "Serial P-102", "ref": "P-102"}]
    assert b.snapshot(books) == before


def test_return_out_by_serial(mabooks):
    books = mabooks
    b.receive(books, "GR-2026-00001", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "3",
                                        "rate": "180.00", "first_serial": "P-101", "serial_count": "3"}])
    out = b.sendback(books, "SB-1", "GR-2026-00001", 1, "1", serial="P-103")
    assert out["cost"] == "180.00"
    assert out["receipt_cost"] == "180.00"
    assert out["ledger_lines"] == [{"account": books.sym("@acct:inv"), "debit": "0.00", "credit": "180.00",
                                    "currency": "USD"}]
    assert status_of(books, "P-103")["status"] == "returned"
    head = b.heads_of(books, "@item:pump", "@wh:main")
    assert (head["qty"], head["value"]) == (Decimal(2), Decimal("360.00"))
    b.verify(books)


def test_return_out_refusals(mabooks):
    books = mabooks
    stocked(books)
    before = b.snapshot(books)
    with books.engine.begin() as conn:
        ctx = books.ctx(conn)
        with pytest.raises(Refusal) as caught:
            stock.preview_return_out(ctx, b.DAY, "GR-2026-00001", 1, "1")
        assert caught.value.code == "serial_required"
        assert [c["ref"] for c in caught.value.data["choices"]] == ["P-101", "P-102", "P-103"]
        with pytest.raises(Refusal) as caught:
            stock.preview_return_out(ctx, b.DAY, "GR-2026-00001", 1, "1", serial="P-999")
        assert caught.value.code == "serial_not_on_line"
        with pytest.raises(Refusal) as caught:
            stock.preview_return_out(ctx, b.DAY, "GR-2026-00001", 1, "1", serial="P-102")
        assert caught.value.code == "serial_not_on_hand"
        assert "it was sold on INV-2026-00007" in caught.value.message
    assert b.snapshot(books) == before


def test_used_number_is_never_received_again(mabooks):
    books = mabooks
    b.receive(books, "GR-2026-00001", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "3",
                                        "rate": "180.00", "first_serial": "P-101", "serial_count": "3"}])
    b.sendback(books, "SB-1", "GR-2026-00001", 1, "1", serial="P-103")
    before = b.snapshot(books)
    with books.engine.begin() as conn:
        from erpclaw_stock import goods_in
        with pytest.raises(Refusal) as caught:
            goods_in.preview_receive(books.ctx(conn), goods_in.ReceiveInput(
                voucher_type="serial_receipt", voucher="rc-2", posting_date=b.DAY, lines=[
                    goods_in.ReceiveLineIn(**books.resolve(
                        {"item": "@item:pump", "warehouse": "@wh:main", "qty": "1", "rate": "180.00",
                         "serial": "P-103"}))]))
    assert caught.value.code == "serial_used"
    assert caught.value.message == "P-103 was returned to the supplier; a serial number is never used again."
    assert b.snapshot(books) == before
    b.verify(books)


def test_written_off_number_is_never_received_again(mabooks):
    books = mabooks
    b.receive(books, "GR-2026-00001", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "3",
                                        "rate": "180.00", "first_serial": "P-101", "serial_count": "3"}])
    with books.engine.begin() as conn:  # a write-off of one serial, through the issue primitives
        ctx = books.ctx(conn)
        [mv] = stock._issue_moves(ctx, [{"item": books.sym("@item:pump"), "warehouse": books.sym("@wh:main"),
                                         "qty": "1", "serial": "P-103"}], b.DAY, lock=True)
        out = stock.ledger_lines(ctx, [mv])
        stock._entry_id(ctx, mv, b.DAY, "stock_write_off", "wo-1")
        ledger.post(ctx, b.DAY, "stock_write_off", "wo-1",
                    [ledger.Line(ln["account"], debit=Decimal(ln["debit"]), credit=Decimal(ln["credit"]))
                     for ln in out])
    assert status_of(books, "P-103")["status"] == "written_off"
    before = b.snapshot(books)
    with books.engine.begin() as conn:
        from erpclaw_stock import goods_in
        with pytest.raises(Refusal) as caught:
            goods_in.preview_receive(books.ctx(conn), goods_in.ReceiveInput(
                voucher_type="serial_receipt", voucher="rc-2", posting_date=b.DAY, lines=[
                    goods_in.ReceiveLineIn(**books.resolve(
                        {"item": "@item:pump", "warehouse": "@wh:main", "qty": "1", "rate": "180.00",
                         "serial": "P-103"}))]))
    assert caught.value.code == "serial_used"
    assert caught.value.message == "P-103 was written off; a serial number is never used again."
    assert b.snapshot(books) == before
    b.verify(books)


def test_goods_receipt_read_carries_each_entry_line_serial(mabooks):
    books = mabooks
    b.receive(books, "GR-2026-00001", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "2",
                                        "rate": "180.00", "first_serial": "P-101", "serial_count": "2"}])
    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        rows = b.entries_of(books, "GR-2026-00001")
        assert [goods_receipts._line(ctx, r).get("serial") for r in rows] == ["P-101", "P-102"]
    card = approvals.propose(books.engine, REGISTRY.contracts["add_supplier"], {"name": "Elm Bearing Foundry"},
                             company_id=books.company)
    assert approvals.approve(books.engine, card.approval_id, card.digest).status == "committed"
    card = approvals.propose(books.engine, REGISTRY.contracts["record_goods_received"], {
        "supplier": "Elm Bearing Foundry", "date": b.DAY.isoformat(), "settlement": "still_owed",
        "warehouse": "Main Warehouse", "lines": [{"item": "Pump", "quantity": "1", "rate": "180.00"}]},
        company_id=books.company)
    assert card.status == "card", card
    made = approvals.approve(books.engine, card.approval_id, card.digest)
    assert made.status == "committed", (made.status, made.text, made.data)
    with books.engine.connect() as conn:
        found = goods_receipts.goods_receipts(books.ctx(conn),
                                              goods_receipts.GoodsReceiptsIn(number=made.data["number"]))
    [receipt] = found["receipts"]
    assert [ln["qty"] for ln in receipt["lines"]] == ["1"]
    assert all("serial" not in ln for ln in receipt["lines"])  # the own receipt names no numbers here
    b.verify(books)


def test_status_lists_the_moves(mabooks):
    books = mabooks
    stocked(books)
    with books.engine.connect() as conn:
        state = serials.status(books.ctx(conn), "P-102")
    assert state["number"] == "P-102"
    assert state["item_id"] == books.sym("@item:pump")
    assert state["status"] == "sold"
    assert state["warehouse_id"] == books.sym("@wh:main")  # the warehouse it left from
    legs = [(e["direction"], e["voucher_type"], e["voucher_id"]) for e in state["entries"]]
    assert legs == [("in", "serial_receipt", "GR-2026-00001"), ("out", "serial_sale", "INV-2026-00007")]
    with books.engine.connect() as conn:
        assert serials.status(books.ctx(conn), "P-999") is None
    b.verify(books)
