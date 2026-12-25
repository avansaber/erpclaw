"""A lot-tracked item's return goes back into the lot it left from, and a return that names the lot goes there."""
from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

TESTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS / "stock_lots"))

from lot_support import DAY, ctx_of, make_books, receive_lot  # noqa: E402

from erpclaw_core import approvals  # noqa: E402
from erpclaw_core import models as m  # noqa: E402
from erpclaw_core.common import Refusal  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402
from erpclaw_sales import tables as t  # noqa: E402
from erpclaw_stock import tables as st  # noqa: E402

D = Decimal


def _run(books, contract: str, **args):
    card = approvals.propose(books["engine"], REGISTRY.contracts[contract], args, company_id=books["company"])
    if card.status != "card":
        return card, card
    return card, approvals.approve(books["engine"], card.approval_id, card.digest)


def test_a_lot_item_returns_into_its_lot(engine, monkeypatch):
    from lot_support import setup_schema

    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    setup_schema(engine)
    books = make_books(engine)
    _, made = _run(books, "add_customer", name="Hooli")
    assert made.status == "committed", made.text
    receive_lot(books, books["jars"], "20", "5.00", lot="A-1", expiry="2027-03-31")
    _, so = _run(books, "create_sales_order", customer="Hooli",
                 items=[{"item": "Glass Jar", "quantity": "8"}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    _, dl = _run(books, "deliver_order", order=so.data["number"])
    assert dl.status == "committed", dl.text
    note = dl.data["number"]
    card, out = _run(books, "record_sales_return", delivery=note,
                     items=[{"item": "Glass Jar", "quantity": "2"}])
    assert card.status == "card", card.text
    assert out.status == "committed", out.text
    assert out.data == {"number": "SR-2026-00001", "total": "10.00"}, out.text
    labels = [label for label, _ in card.card["lines"]]
    assert "Lot A-1, expires 31 Mar 2027" in labels, labels
    with books["engine"].connect() as conn:
        ctx = ctx_of(conn, books)
        from erpclaw_stock import service as stock

        assert stock.verify_stock(ctx) == []
        head = stock.head(ctx, books["jars"], books["warehouse"])
        assert (head["qty"], head["value"]) == (D("14"), D("70.00"))


def test_naming_the_lot_on_a_return_takes_the_goods_back_into_it(engine, monkeypatch):
    from lot_support import setup_schema

    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    setup_schema(engine)
    books = make_books(engine)
    _, made = _run(books, "add_customer", name="Hooli")
    assert made.status == "committed", made.text
    receive_lot(books, books["jars"], "20", "5.00", lot="A-1", expiry="2027-03-31")
    _, so = _run(books, "create_sales_order", customer="Hooli",
                 items=[{"item": "Glass Jar", "quantity": "8"}], delivery_date="2026-11-20")
    assert so.status == "committed", so.text
    _, dl = _run(books, "deliver_order", order=so.data["number"])
    assert dl.status == "committed", dl.text
    card, out = _run(books, "record_sales_return", delivery=dl.data["number"],
                     items=[{"item": "Glass Jar", "quantity": "2", "lot": "A-1"}])
    assert out.status == "committed", out.text
    assert "Lot A-1, expires 31 Mar 2027" in [label for label, _ in card.card["lines"]]
    with pytest.raises(Refusal) as caught:  # a lot that the goods did not leave from
        approvals.propose(books["engine"], REGISTRY.contracts["record_sales_return"],
                          {"delivery": dl.data["number"],
                           "items": [{"item": "Glass Jar", "quantity": "1", "lot": "Z-9"}]},
                          company_id=books["company"])
    assert caught.value.code == "lot_not_on_line", caught.value.message
