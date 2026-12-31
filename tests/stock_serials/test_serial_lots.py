"""An item marked for lots and serials takes both on each line; a serial's refusal names a document no number lookup
answers by its kind; a number two items carry is asked about when no item is named."""
from decimal import Decimal

import pytest

from erpclaw_core.common import Refusal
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




@pytest.fixture(params=["fifo", "moving_average"])
def books(engine, monkeypatch, request):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name=f"serial lots {request.param}", method=request.param)
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    books = b.make_books(engine, _case, marked=False)
    b.mark_tracked(books, lot_tracked=True)
    return books


def preview_issue(books, lines):
    with books.engine.connect() as conn:
        return stock.preview_issue(books.ctx(conn), b.DAY, books.resolve(lines))


def test_lot_and_serials_on_one_line(books):
    out = b.receive(books, "GR-2026-00001", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "2",
                                              "rate": "180.00", "lot": "L-1", "first_serial": "P-101",
                                              "serial_count": "2"}])
    assert out["lines"][0]["value"] == "360.00"
    assert [r["label"] for r in out["lines"][0]["card_rows"]] == ["Lot L-1", "Serials"]
    assert out["lines"][0]["card_rows"][1]["value"] == "2 unit: P-101 to P-102"
    assert out["lines"][0]["card_rows"][0]["figures"] == [{"text": "2", "kind": "quantity"}]
    rows = b.entries_of(books, "GR-2026-00001")
    assert len(rows) == 2 and all(r["lot_id"] is not None and r["serial_id"] is not None for r in rows)
    assert len({r["lot_id"] for r in rows}) == 1
    sold = b.sell(books, "INV-2026-00007", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                             "serial": "p-102"}])
    assert sold["lines"][0]["cost"] == "180.00"
    assert [r["label"] for r in sold["lines"][0]["card_rows"]] == ["Lot L-1", "Serial P-102"]
    [entry] = b.entries_of(books, "INV-2026-00007")
    assert (entry["lot_id"], entry["qty"]) == (rows[0]["lot_id"], Decimal(1))
    assert entry["serial_id"] == rows[1]["serial_id"]
    b.verify(books)


def test_a_serial_named_with_another_lot_is_refused(books):
    b.receive(books, "GR-2026-00001", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                        "rate": "180.00", "lot": "L-1", "serial": "P-101"}])
    b.receive(books, "GR-2026-00002", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                        "rate": "180.00", "lot": "L-2", "serial": "P-201"}])
    before = b.snapshot(books)
    with pytest.raises(Refusal) as caught:
        preview_issue(books, [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1", "serial": "P-101",
                               "lot": "L-2"}])
    assert caught.value.code == "serial_not_on_hand"
    assert caught.value.message == "P-101 is not in lot L-2; it is in lot L-1."
    out = preview_issue(books, [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1", "serial": "P-101",
                                 "lot": "l-1"}])
    assert [r["label"] for r in out["lines"][0]["card_rows"]] == ["Lot L-1", "Serial P-101"]
    assert b.snapshot(books) == before
    b.verify(books)


def test_a_document_no_lookup_answers_is_named_by_its_kind(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name="serial words")
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine, numbers=False)
    books = b.make_books(engine, _case)
    b.receive(books, "GR-2026-00001", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "2",
                                        "rate": "180.00", "first_serial": "P-101", "serial_count": "2"}])
    b.sell(books, "INV-2026-00007", [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1",
                                      "serial": "P-102"}])
    with pytest.raises(Refusal) as caught:
        preview_issue(books, [{"item": "@item:pump", "warehouse": "@wh:main", "qty": "1", "serial": "P-102"}])
    assert caught.value.code == "serial_not_on_hand"
    assert caught.value.message == "P-102 is not in stock in Main Warehouse; it was sold on a serial sale."
    b.verify(books)


def test_a_number_of_two_items_is_asked_about(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = b.case(name="serial two items", items={
        "@item:pump": {"method": "fifo"}, "@item:valve": {"method": "fifo"}})
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    b.install_serial(monkeypatch, engine)
    books = b.make_books(engine, _case)
    b.mark_tracked(books, "@item:valve")
    b.receive(books, "GR-2026-00001", [
        {"item": "@item:pump", "warehouse": "@wh:main", "qty": "1", "rate": "180.00", "serial": "V-7"},
        {"item": "@item:valve", "warehouse": "@wh:main", "qty": "1", "rate": "20.00", "serial": "V-7"}])
    with books.engine.connect() as conn:
        ctx = books.ctx(conn)
        with pytest.raises(Refusal) as caught:
            serials.status(ctx, "v-7")
        assert caught.value.code == "serial_ambiguous"
        assert [c["label"] for c in caught.value.data["choices"]] == ["Pump", "Valve"]
        state = serials.status(ctx, "v-7", books.sym("@item:valve"))
    assert (state["status"], state["item_id"]) == ("on_hand", books.sym("@item:valve"))
    b.verify(books)
