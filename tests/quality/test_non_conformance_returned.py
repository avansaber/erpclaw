"""A non-conformance on a receipt line whose goods all went back says that they are gone."""
from __future__ import annotations

from decimal import Decimal

from erpclaw_stock import service as stock

from test_inspections import BRACKET, books

GONE = "all returned, no longer on hand"
RAISE = {"subject": "Torn seals", "details": "Seals tore at the edges."}


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def _says_gone(card):
    rows = _rows(card)
    assert (rows["Linked state"], rows.get("Goods")) == ("open", GONE)


def test_a_purchase_line_returned_in_full_says_its_goods_are_no_longer_on_hand(books):
    """Some of the goods sent back says nothing; all of them says so on every card and on the read."""
    receipt = books.purchase()
    link = {**RAISE, "link_kind": "purchase_receipt", "target": receipt, "line": 1}
    number = books.play("raise_non_conformance", **link)["number"]

    def send_back(quantity):
        books.play("return_to_supplier", receipt=receipt,
                   lines=[{"line": 1, "item": BRACKET, "quantity": quantity}])

    send_back("4")
    assert "Goods" not in _rows(books.card("resolve_non_conformance", non_conformance=number))
    assert "goods_state" not in books.read("get_non_conformance", non_conformance=number)
    send_back("6")
    for action in ("resolve_non_conformance", "cancel_non_conformance"):
        _says_gone(books.card(action, non_conformance=number))
    out = books.act("get_non_conformance", non_conformance=number)
    assert out["data"]["linked_state"] == "open" and out["data"].get("goods_state") == GONE
    assert f"Goods · {GONE}" in out["text"]
    books.play("cancel_non_conformance", non_conformance=number)
    _says_gone(books.card("raise_non_conformance", **link))
    inspection = books.inspection(BRACKET, purchase_receipt=receipt, line=1)
    _says_gone(books.card("raise_non_conformance", **RAISE, inspection=inspection))


def test_a_stock_receipt_line_says_so_only_when_every_unit_went_back(books, monkeypatch):
    """A line of serials has one entry for each unit: the goods are gone only when every one went back."""
    books.item("Pump", serial_tracked=True)
    receipt = books.receive("Pump", "2", first_serial="P-1", serial_count="2")
    link = {**RAISE, "link_kind": "stock_receipt", "target": receipt, "line": 1}
    assert "Goods" not in _rows(books.card("raise_non_conformance", **link))
    # No card returns goods against a plain goods receipt, so the returned figure itself stands in.
    asked = []

    def first_unit_only(ctx, entry):
        asked.append(entry)
        return Decimal(1 if entry == asked[0] else 0), Decimal(0)

    monkeypatch.setattr(stock, "returned_against", first_unit_only)
    assert "Goods" not in _rows(books.card("raise_non_conformance", **link))
    monkeypatch.setattr(stock, "returned_against", lambda ctx, entry: (Decimal(1), Decimal(2)))
    _says_gone(books.card("raise_non_conformance", **link))
