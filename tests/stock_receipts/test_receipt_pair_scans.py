"""Scans on the goods-in pair and the supplier return: a set scan is resolved before the service, it must name
the line's item, and its unit is the line's when the line names none."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_stock import goods_in

import receipt_books as books
import receipt_pair_consumer as consumer
from service_plugins import install  # tests/ is on the path


@pytest.fixture
def made(monkeypatch):
    with books.books_ctx(monkeypatch) as pair:
        yield pair


def _ready(eng, owner):
    books.add_stock_item(eng, owner, "Widget", price="12.00", method="fifo")
    books.add_stock_item(eng, owner, "Gizmo", price="40.00", method="fifo")
    books.ensure_extended_schema(eng)
    books.add_barcode_row(eng, "W-1", "plain", "Widget")
    books.add_barcode_row(eng, "G-1", "plain", "Gizmo")


def _play(eng, owner, action, fields):
    card = door.act(eng, action, dict(fields), owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return card, posted


def _refuse(eng, owner, action, fields):
    out = door.act(eng, action, dict(fields), owner)
    assert out["kind"] == "refusal", out
    return out


def _receive(eng, owner, voucher, lines):
    return _play(eng, owner, "receive_scanned_goods",
                 {"voucher": voucher, "posting_date": books.TODAY, "lines": lines})


def test_pair_receive_with_scan(made, monkeypatch):
    eng, owner = made
    install(monkeypatch, eng, consumer.plugin())
    _ready(eng, owner)
    item = books.item_id(eng, "Widget")
    _receive(eng, owner, "pair-1", [{"item": item, "qty": "10", "rate": "12.00", "scan": "W-1"}])
    from erpclaw_stock import tables as t
    with eng.connect() as conn:
        heads = conn.execute(select(t.head)).mappings().all()
        assert len(heads) == 1
        assert str(heads[0]["qty"]) == "10" and str(heads[0]["value"]) == "120.00"


def test_pair_unknown_scan_is_refused(made, monkeypatch):
    eng, owner = made
    install(monkeypatch, eng, consumer.plugin())
    _ready(eng, owner)
    item = books.item_id(eng, "Widget")
    out = _refuse(eng, owner, "receive_scanned_goods",
                  {"voucher": "pair-1", "posting_date": books.TODAY,
                   "lines": [{"item": item, "qty": "10", "rate": "12.00", "scan": "no-such-code"}]})
    assert out["code"] == "scan_unknown", out
    assert out["field"] == "scan", out


def test_pair_scan_refusal_names_the_line(made, monkeypatch):
    eng, owner = made
    install(monkeypatch, eng, consumer.plugin())
    _ready(eng, owner)
    item = books.item_id(eng, "Widget")
    inp = goods_in.ReceiveInput(voucher_type=consumer.RECEIPT_TYPE, voucher="pair-1",
                                posting_date=books.TODAY,
                                lines=[{"item": item, "qty": "10", "rate": "12.00"},
                                       {"item": item, "qty": "10", "rate": "12.00", "scan": "no-such-code"}])
    with eng.connect() as conn:
        with pytest.raises(Refusal) as caught:
            goods_in.preview_receive(company_ctx(conn, company_id=books.company_id(eng)), inp)
    assert caught.value.code == "scan_unknown"
    assert caught.value.data == {"field": "scan", "line": 2}


def test_pair_scan_beside_another_item_is_refused(made, monkeypatch):
    eng, owner = made
    install(monkeypatch, eng, consumer.plugin())
    _ready(eng, owner)
    other = books.item_id(eng, "Gizmo")
    out = _refuse(eng, owner, "receive_scanned_goods",
                  {"voucher": "pair-1", "posting_date": books.TODAY,
                   "lines": [{"item": other, "qty": "10", "rate": "40.00", "scan": "W-1"}]})
    assert out["code"] == "scan_mismatch", out
    assert out["field"] == "scan", out


def test_pair_box_barcode_gives_the_unit(made, monkeypatch):
    eng, owner = made
    install(monkeypatch, eng, consumer.plugin())
    books.add_stock_item(eng, owner, "Nail", price="0.03", method="fifo")
    books.ensure_extended_schema(eng)
    books.add_unit_row(eng, "each", "each", "1")
    books.add_unit_row(eng, "box", "each", "1000")
    books.add_barcode_row(eng, "BOX-1", "plain", "Nail", unit="box")
    item = books.item_id(eng, "Nail")
    _receive(eng, owner, "pair-1", [{"item": item, "qty": "10", "rate": "30.00", "scan": "BOX-1"}])
    from erpclaw_stock import tables as t
    with eng.connect() as conn:
        heads = conn.execute(select(t.head)).mappings().all()
        assert len(heads) == 1
        assert str(heads[0]["qty"]) == "10000" and str(heads[0]["value"]) == "300.00"
    entries = books.entry_rows(eng)
    assert len(entries) == 1
    assert entries[0]["unit"] == "box" and str(entries[0]["unit_qty"]) == "10"


def test_pair_scan_beside_another_unit_is_refused(made, monkeypatch):
    eng, owner = made
    install(monkeypatch, eng, consumer.plugin())
    books.add_stock_item(eng, owner, "Nail", price="0.03", method="fifo")
    books.ensure_extended_schema(eng)
    books.add_unit_row(eng, "each", "each", "1")
    books.add_unit_row(eng, "box", "each", "1000")
    books.add_barcode_row(eng, "BOX-1", "plain", "Nail", unit="box")
    item = books.item_id(eng, "Nail")
    out = _refuse(eng, owner, "receive_scanned_goods",
                  {"voucher": "pair-1", "posting_date": books.TODAY,
                   "lines": [{"item": item, "qty": "10", "rate": "30.00", "scan": "BOX-1",
                              "unit": "each"}]})
    assert out["code"] == "scan_mismatch", out
    assert out["field"] == "scan", out


def test_supplier_return_with_scan(made, monkeypatch):
    eng, owner = made
    install(monkeypatch, eng, consumer.plugin())
    _ready(eng, owner)
    item = books.item_id(eng, "Widget")
    _receive(eng, owner, "pair-1", [{"item": item, "qty": "10", "rate": "12.00"}])
    _play(eng, owner, "send_scanned_goods_back",
          {"voucher": "pret-1", "posting_date": books.TODAY, "original_voucher": "pair-1",
           "original_line": 1, "qty": "4", "scan": "W-1"})
    from erpclaw_stock import tables as t
    with eng.connect() as conn:
        heads = conn.execute(select(t.head)).mappings().all()
        assert str(heads[0]["qty"]) == "6" and str(heads[0]["value"]) == "72.00"


def test_supplier_return_scan_beside_another_item_is_refused(made, monkeypatch):
    eng, owner = made
    install(monkeypatch, eng, consumer.plugin())
    _ready(eng, owner)
    item = books.item_id(eng, "Widget")
    _receive(eng, owner, "pair-1", [{"item": item, "qty": "10", "rate": "12.00"}])
    out = _refuse(eng, owner, "send_scanned_goods_back",
                  {"voucher": "pret-1", "posting_date": books.TODAY, "original_voucher": "pair-1",
                   "original_line": 1, "qty": "4", "scan": "G-1"})
    assert out["code"] == "scan_mismatch", out
    assert out["field"] == "scan", out
