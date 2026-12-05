"""A receipt with none of the new fields: today's card, pairs and posting exactly,
through the door and through the books server's tool call."""
from __future__ import annotations

import pytest

from erpclaw_core import door

import receipt_books as books

FIELDS = {"supplier": books.SUPPLIER, "settlement": "still_owed",
          "lines": [{"item": "Copper Wire", "quantity": "10", "rate": "30.00"}]}


@pytest.fixture
def made(monkeypatch):
    with books.books_ctx(monkeypatch) as pair:
        yield pair


def _check_card_and_posting(card, posted):
    assert books.filled_map(card) == {"date": books.TODAY, "warehouse": books.WAREHOUSE}
    assert len(card["filled_in"]) == 2
    found = books.rows(card)
    assert found["Copper Wire"]["amounts"] == ["30.00", "300.00"]
    assert "10 each at 30.00 USD per each" in found["Copper Wire"]["value"]
    assert "into Main Warehouse (0 on hand now)" in found["Copper Wire"]["value"]
    assert found["Total"]["amounts"] == ["300.00"]
    assert found["Total owed"]["amounts"] == ["300.00"]
    assert [part["amount"] for part in card["books"]] == ["300.00", "300.00"]
    assert [row["label"] for row in card["rows"]] == [
        "Company", "Supplier", "Date", "Copper Wire", "Total", "Settlement", "Total owed",
        "Accounting destination"]
    assert posted["data"]["number"] == "GR-2026-00001"
    assert posted["data"]["posting_date"] == books.TODAY
    assert [(line["account"], line["side"], line["amount"], line["party"])
            for line in posted["ledger"][0]["lines"]] == [
        ("1300", "debit", "300.00", None), ("2100", "credit", "300.00", books.SUPPLIER)]


def test_plain_receipt_through_the_door(made):
    eng, owner = made
    books.add_stock_item(eng, owner, "Copper Wire", price="30.00")
    card, posted = books.play(eng, owner, FIELDS)
    _check_card_and_posting(card, posted)


def test_plain_receipt_through_the_server_tool(made):
    eng, owner = made
    books.add_stock_item(eng, owner, "Copper Wire", price="30.00")
    posted = books.mcp_post(eng, owner, FIELDS, "s-receipt-plain")
    assert posted["data"]["number"] == "GR-2026-00001"
    assert posted["data"]["posting_date"] == books.TODAY
    card = door.act(eng, "record_goods_received", dict(FIELDS), owner)
    assert card["kind"] == "card", card
    assert "into Main Warehouse (10 on hand now)" in books.rows(card)["Copper Wire"]["value"]
