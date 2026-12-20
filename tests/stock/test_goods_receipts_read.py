"""The `goods_receipts` read by number and by supplier: the full shape, `returned`, `reversed`, and
`receipt_unknown`. It writes nothing."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core import models as m
from erpclaw_core.common import Refusal
from erpclaw_core.plugins import REGISTRY, call_service
from erpclaw_stock import tables as t

import goods_in_consumer as receiver
from service_plugins import install  # tests/ is on the path
from stock_fixtures import Books, consumer as stockuser
from test_goods_in_pair import DAY, case, verify
from test_return_out import FIRST, SUPPLIER, add_supplier, goods_receipt, sendback
from conftest import file_books

from erpclaw_core.db import create_all
from erpclaw_core.setup import create_company




@pytest.fixture
def books(engine, monkeypatch):
    engine = file_books(engine)
    create_all(engine)
    _case = case(name="goods receipts", items={"@item:wire": {"method": "moving_average"},
                                                             "@item:bolt": {"method": "moving_average"}})
    create_company(engine, f"Stock fixture {_case['name']}", _case["books"]["currency"])
    install(monkeypatch, engine, receiver.plugin(), stockuser())
    books = Books(engine, _case)
    add_supplier(books)
    return books


def read(books, **lookup):
    with books.engine.begin() as conn:
        return call_service(books.ctx(conn), receiver.NAME, "stock.goods_receipts", lookup)


def supplier_id(books, name=SUPPLIER):
    with books.engine.connect() as conn:
        return conn.execute(select(m.party.c.id).where(
            m.party.c.company_id == books.company, m.party.c.name == name)).scalar_one()


def test_by_number_returns_the_full_shape(books):
    first = goods_receipt(books, "10", "2.00", when=FIRST)
    card = approvals.propose(books.engine, REGISTRY.contracts["record_goods_received"], {
        "supplier": SUPPLIER, "date": DAY.isoformat(), "settlement": "paid_now", "paid_from": "1100",
        "warehouse": "Main Store", "lines": [{"item": "Wire", "quantity": "10", "rate": "2.00"},
                                             {"item": "Bolt", "quantity": "3", "rate": "5.00"}]},
        company_id=books.company)
    out = approvals.approve(books.engine, card.approval_id, card.digest)
    assert out.status == "committed", (out.status, out.text, out.data)
    before = books.snapshot()
    found = read(books, number=out.data["number"])
    assert books.snapshot() == before  # a read writes nothing
    assert [r["number"] for r in found["receipts"]] == [out.data["number"]]
    receipt = found["receipts"][0]
    assert receipt["voucher"] == out.data["voucher_id"]
    assert receipt["posting_date"] == DAY.isoformat()
    assert receipt["supplier"] == supplier_id(books)
    assert receipt["settlement"] == "paid_now"
    assert receipt["total"] == "35.00" and receipt["currency"] == "USD"
    assert receipt["reversed"] is False
    assert "card_rows" not in receipt
    assert [(ln["line"], ln["qty"], ln["value"], ln["returned"]) for ln in receipt["lines"]] == \
        [(1, "10", "20.00", "0"), (2, "3", "15.00", "0")]
    assert receipt["lines"][0]["item"] == books.sym("@item:wire")
    assert receipt["lines"][1]["item"] == books.sym("@item:bolt")
    assert all(ln["warehouse"] == books.sym("@wh:main") for ln in receipt["lines"])
    assert all({"lot", "serial", "expiry", "unit", "bin"}.isdisjoint(ln) for ln in receipt["lines"])
    with books.engine.connect() as conn:
        entries = conn.execute(select(t.entry.c.id).where(
            t.entry.c.company_id == books.company, t.entry.c.voucher_id == out.data["voucher_id"]).order_by(
            t.entry.c.line_no)).scalars().all()
    assert [ln["entry"] for ln in receipt["lines"]] == list(entries)
    assert first["number"] != out.data["number"]
    verify(books)


def test_by_supplier_lists_newest_first(books):
    add_supplier(books, "Other Parts")
    old = goods_receipt(books, "10", "2.00", when=FIRST)
    card = approvals.propose(books.engine, REGISTRY.contracts["record_goods_received"], {
        "supplier": "Other Parts", "date": date(2026, 10, 5).isoformat(), "settlement": "still_owed",
        "warehouse": "Main Store", "lines": [{"item": "Wire", "quantity": "1", "rate": "1.00"}]},
        company_id=books.company)
    assert approvals.approve(books.engine, card.approval_id, card.digest).status == "committed"
    new = goods_receipt(books, "4", "2.50", when=DAY)
    found = read(books, supplier=supplier_id(books))
    assert [r["number"] for r in found["receipts"]] == [new["number"], old["number"]]
    assert [r["total"] for r in found["receipts"]] == ["10.00", "20.00"]
    verify(books)


def test_supplier_list_stops_at_fifty(books):
    numbers = [goods_receipt(books, "1", "1.00", when=DAY)["number"] for _ in range(51)]
    found = read(books, supplier=supplier_id(books))
    assert [r["number"] for r in found["receipts"]] == numbers[::-1][:50]
    verify(books)


def test_returned_and_reversed(books):
    from erpclaw_stock import reverse_goods_received

    data = goods_receipt(books, "10", "2.00", when=FIRST)
    sendback(books, "sb-g", data["voucher_id"], 1, "3", when=date(2026, 10, 5))
    assert read(books, number=data["number"])["receipts"][0]["lines"][0]["returned"] == "3"
    assert read(books, number=data["number"])["receipts"][0]["reversed"] is False
    other = goods_receipt(books, "2", "2.00", when=date(2026, 10, 6))
    card = approvals.propose(books.engine, REGISTRY.contracts[reverse_goods_received.NAME],
                             {"delivery": other["number"], "date": DAY.isoformat()}, company_id=books.company)
    assert approvals.approve(books.engine, card.approval_id, card.digest).status == "committed"
    assert read(books, number=other["number"])["receipts"][0]["reversed"] is True
    verify(books)


def test_unknown_number_supplier_and_lookup_shapes(books):
    goods_receipt(books, "10", "2.00", when=FIRST)
    before = books.snapshot()
    with pytest.raises(Refusal) as caught:
        read(books, number="GR-2026-9999")
    assert caught.value.code == "receipt_unknown"
    assert caught.value.data == {"number": "GR-2026-9999"}
    with pytest.raises(Refusal) as caught:
        read(books, supplier="no-such-supplier")
    assert caught.value.code == "supplier_unknown"
    with pytest.raises(Refusal) as caught:
        read(books, number="GR-2026-0001", supplier=supplier_id(books))
    assert caught.value.code == "receipt_lookup_both"
    with pytest.raises(Refusal) as caught:
        read(books)
    assert caught.value.code == "receipt_lookup_missing"
    assert books.snapshot() == before
