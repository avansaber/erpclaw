"""An unknown price list is refused with the company's own lists as its choices, so the owner can pick one."""
from __future__ import annotations

import pytest

from erpclaw_core import db, door, setup
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_sales.price_lists import LIST_ITEM_PRICES, ListItemPrices

from conftest import drop_everything, empty_books
from price_list_books import Books


def _two_lists(b: Books) -> None:
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    for name, rate in (("Wholesale", "25.00"), ("Retail", "30.00")):
        _, done = b.run("set_item_price", price_list=name, item="Copper Wire", rate=rate)
        assert done.status == "committed", done.text


def test_linking_an_unknown_list_offers_the_lists(engine):
    b = Books(engine)
    _two_lists(b)
    with pytest.raises(Refusal) as caught:
        b.run("set_customer_price_list", customer="Hooli", price_list="Trade")
    err = caught.value
    assert err.code == "price_list_unknown"
    assert err.message == "I can't find a price list called 'Trade'."
    assert err.options == ["Retail", "Wholesale"]
    assert err.data["field"] == "price_list"
    assert err.data["choices"] == [{"label": "Retail", "ref": "Retail"},
                                   {"label": "Wholesale", "ref": "Wholesale"}]


def test_reading_an_unknown_list_offers_the_lists(engine):
    b = Books(engine)
    _two_lists(b)
    with pytest.raises(Refusal) as caught, b.engine.connect() as conn:
        LIST_ITEM_PRICES.run(company_ctx(conn, company_id=b.company), ListItemPrices(price_list="Trade"))
    err = caught.value
    assert err.code == "price_list_unknown"
    assert err.options == ["Retail", "Wholesale"]
    assert [c["ref"] for c in err.data["choices"]] == ["Retail", "Wholesale"]


def test_no_lists_means_no_choices(engine):
    b = Books(engine)
    b.customer("Hooli")
    b.item("Copper Wire", "28.00")
    with pytest.raises(Refusal) as caught:
        b.run("set_customer_price_list", customer="Hooli", price_list="Wholesale")
    err = caught.value
    assert err.code == "price_list_unknown"
    assert err.options == []
    assert err.data["choices"] == []


def test_the_lists_are_the_company_s_own(engine):
    other = Books(engine, "Other Co")
    other.customer("Acme")
    other.item("Steel Rod", "9.00")
    _, done = other.run("set_item_price", price_list="Export", item="Steel Rod", rate="8.00")
    assert done.status == "committed", done.text
    b = Books(engine)
    _two_lists(b)
    with pytest.raises(Refusal) as caught:
        b.run("set_customer_price_list", customer="Hooli", price_list="Trade")
    assert caught.value.options == ["Retail", "Wholesale"]


@pytest.fixture
def door_books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    try:
        setup.create_company(eng, "Test Co")
        db.mark_demo(eng)
        owner = door.person(eng)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted


def test_the_door_shows_each_list_as_a_choice(door_books):
    engine, owner = door_books
    _approve(engine, owner, door.act(engine, "add_customer", {"name": "Hooli"}, owner))
    _approve(engine, owner, door.act(engine, "add_item", {
        "name": "Copper Wire", "price": "28.00", "unit": "each", "kind": "service"}, owner))
    for name, rate in (("Wholesale", "25.00"), ("Retail", "30.00")):
        _approve(engine, owner, door.act(engine, "set_item_price", {
            "price_list": name, "item": "Copper Wire", "rate": rate}, owner))
    refused = door.act(engine, "set_customer_price_list",
                       {"customer": "Hooli", "price_list": "Trade"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused["code"] == "price_list_unknown"
    assert refused["field"] == "price_list"
    assert refused["choices"] == [{"label": "Retail", "fields": {"price_list": "Retail"}},
                                  {"label": "Wholesale", "fields": {"price_list": "Wholesale"}}]
