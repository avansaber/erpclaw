"""A card row carries its figures with it.

Each stock output that shows rows back to the calling document keeps a planted
row and its quantity figure through validation and back to plain data. Without
a row, or without a figure, the key is left out.
"""
from __future__ import annotations

from erpclaw_stock import CardFigure, CardRow, Cost, PreviewReturnOut, ReturnOut
from erpclaw_stock.goods_in import (PreviewReceiveOut, PreviewReturnOutOut, ReceiveLineOut, ReceiveOut,
                                    ReturnOutOut)
from erpclaw_stock.goods_receipts import GoodsReceiptsOut, ReceiptLineOut, ReceiptOut


def planted():
    return CardRow(label="Lot B-12", value="100", figures=[CardFigure(text="100", kind="quantity")])


def test_row_without_figures_leaves_them_out():
    assert CardRow(label="Lot B-12", value="100").model_dump() == {"label": "Lot B-12", "value": "100"}
    assert planted().model_dump()["figures"] == [{"text": "100", "kind": "quantity"}]


def test_cost_carries_a_planted_row():
    assert "card_rows" not in Cost(cost="8.00", currency="USD").model_dump()
    out = Cost(cost="8.00", currency="USD", card_rows=[planted()]).model_dump()
    assert out["card_rows"][0]["figures"] == [{"text": "100", "kind": "quantity"}]


def test_return_in_outputs_carry_a_planted_row():
    ledgers = [{"account": "inv", "debit": "8.00", "credit": "0.00", "currency": "USD"}]
    assert "card_rows" not in PreviewReturnOut(
        cost="8.00", currency="USD", ledger_lines=ledgers, read_set=[["stock_head", "h"]]).model_dump()
    out = PreviewReturnOut(cost="8.00", currency="USD", ledger_lines=ledgers,
                           read_set=[["stock_head", "h"]], card_rows=[planted()]).model_dump()
    assert out["card_rows"][0]["figures"] == [{"text": "100", "kind": "quantity"}]
    assert "card_rows" not in ReturnOut(
        cost="8.00", currency="USD", ledger_lines=ledgers, entry_id="e").model_dump()
    out = ReturnOut(cost="8.00", currency="USD", ledger_lines=ledgers, entry_id="e",
                    card_rows=[planted()]).model_dump()
    assert out["card_rows"][0]["figures"] == [{"text": "100", "kind": "quantity"}]


def test_goods_in_lines_carry_a_planted_row():
    line = {"warehouse": "wh", "name": "Main", "value": "20.00", "currency": "USD"}
    assert "card_rows" not in ReceiveLineOut(**line).model_dump()
    assert ReceiveLineOut(**line, card_rows=[planted()]).model_dump()["card_rows"][0]["figures"] == \
        [{"text": "100", "kind": "quantity"}]
    ledgers = [{"account": "inv", "debit": "20.00", "credit": "0.00", "currency": "USD"}]
    preview = PreviewReceiveOut(lines=[{**line, "card_rows": [planted().model_dump()]}],
                                ledger_lines=ledgers, read_set=[]).model_dump()
    assert preview["lines"][0]["card_rows"][0]["figures"] == [{"text": "100", "kind": "quantity"}]
    written = ReceiveOut(lines=[{**line, "card_rows": [planted().model_dump()]}],
                         ledger_lines=ledgers, entry_ids=["e"]).model_dump()
    assert written["lines"][0]["card_rows"][0]["figures"] == [{"text": "100", "kind": "quantity"}]


def test_return_out_outputs_carry_a_planted_row():
    ledgers = [{"account": "inv", "debit": "0.00", "credit": "8.00", "currency": "USD"}]
    assert "card_rows" not in PreviewReturnOutOut(
        cost="8.00", receipt_cost="8.00", currency="USD", ledger_lines=ledgers,
        read_set=[["stock_head", "h"]]).model_dump()
    out = PreviewReturnOutOut(cost="8.00", receipt_cost="8.00", currency="USD", ledger_lines=ledgers,
                              read_set=[["stock_head", "h"]], card_rows=[planted()]).model_dump()
    assert out["card_rows"][0]["figures"] == [{"text": "100", "kind": "quantity"}]
    assert "card_rows" not in ReturnOutOut(
        cost="8.00", receipt_cost="8.00", currency="USD", ledger_lines=ledgers, entry_id="e").model_dump()
    out = ReturnOutOut(cost="8.00", receipt_cost="8.00", currency="USD", ledger_lines=ledgers, entry_id="e",
                       card_rows=[planted()]).model_dump()
    assert out["card_rows"][0]["figures"] == [{"text": "100", "kind": "quantity"}]


def test_goods_receipts_carry_a_planted_row():
    line = {"line": 1, "item": "i", "warehouse": "w", "qty": "10", "value": "20.00", "entry": "e",
            "returned": "0"}
    assert {"lot", "serial", "expiry", "unit", "bin"}.isdisjoint(ReceiptLineOut(**line).model_dump())
    head = {"number": "GR-2026-00001", "voucher": "v", "posting_date": "2026-10-01", "supplier": "s",
            "settlement": "still_owed", "account": "a", "total": "20.00", "currency": "USD", "reversed": False,
            "lines": [line]}
    assert "card_rows" not in ReceiptOut(**head).model_dump()
    out = ReceiptOut(**head, card_rows=[planted()]).model_dump()
    assert out["card_rows"][0]["figures"] == [{"text": "100", "kind": "quantity"}]
    wrapped = GoodsReceiptsOut(receipts=[{**head, "card_rows": [planted().model_dump()]}]).model_dump()
    assert wrapped["receipts"][0]["card_rows"][0]["figures"] == [{"text": "100", "kind": "quantity"}]
