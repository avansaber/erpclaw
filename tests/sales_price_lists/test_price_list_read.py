"""The rates read: every rate per list and item, the list filter and the item filter."""
from __future__ import annotations

import pytest

from erpclaw_core.common import Refusal, company_ctx

from erpclaw_sales.price_lists import LIST_ITEM_PRICES, ListItemPrices

from price_list_books import Books

RUN = LIST_ITEM_PRICES.run


def _read(b, **fields):
    with b.engine.connect() as conn:
        return RUN(company_ctx(conn, company_id=b.company), ListItemPrices(**fields))


def _seeded(b: Books) -> None:
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    b.item("Circuit Board", "45.00")
    for price_list, item, rate in (("Wholesale", "Copper Wire", "25.00"),
                                  ("Wholesale", "Circuit Board", "40.00"),
                                  ("Retail", "Copper Wire", "30.00")):
        _, out = b.run("set_item_price", price_list=price_list, item=item, rate=rate)
        assert out.status == "committed", out.text


def test_full_read_lists_every_rate_by_list_then_item(engine):
    b = Books(engine)
    _seeded(b)
    out = _read(b)
    assert out.data["count"] == 3, out.text
    assert out.data["rows"] == [
        {"price_list": "Retail", "item": "Copper Wire", "rate": "30.00"},
        {"price_list": "Wholesale", "item": "Circuit Board", "rate": "40.00"},
        {"price_list": "Wholesale", "item": "Copper Wire", "rate": "25.00"}], out.text
    assert [(a.what, a.of, a.value) for a in out.amounts] == [
        ("rate", "Retail:Copper Wire", "30.00"),
        ("rate", "Wholesale:Circuit Board", "40.00"),
        ("rate", "Wholesale:Copper Wire", "25.00")], out.text
    assert out.text.splitlines()[0] == "Item prices: 3."


def test_list_filter_and_item_filter(engine):
    b = Books(engine)
    _seeded(b)
    only_list = _read(b, price_list="Wholesale")
    assert only_list.data["count"] == 2, only_list.text
    assert [(a.of, a.value) for a in only_list.amounts] == [
        ("Wholesale:Circuit Board", "40.00"), ("Wholesale:Copper Wire", "25.00")]
    only_item = _read(b, item="Copper Wire")
    assert only_item.data["count"] == 2, only_item.text
    assert [(a.of, a.value) for a in only_item.amounts] == [
        ("Retail:Copper Wire", "30.00"), ("Wholesale:Copper Wire", "25.00")]
    both = _read(b, price_list="Retail", item="Copper Wire")
    assert both.data["count"] == 1, both.text
    assert both.data["rows"] == [{"price_list": "Retail", "item": "Copper Wire", "rate": "30.00"}]
    assert [(a.of, a.value) for a in both.amounts] == [("Retail:Copper Wire", "30.00")]
    assert _read(b, price_list="Retail", item="Circuit Board").data["count"] == 0


def test_empty_read_and_unknown_filters(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    out = _read(b)
    assert out.data == {"count": 0, "rows": []}, out.text
    assert out.text == "Item prices: none."
    assert out.amounts == []
    with pytest.raises(Refusal) as caught:
        _read(b, price_list="Wholesale")
    assert caught.value.code == "price_list_unknown"
    with pytest.raises(Refusal) as caught:
        _read(b, item="Steel Rod")
    assert caught.value.code == "item_unknown"
