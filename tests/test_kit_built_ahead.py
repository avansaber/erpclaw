"""Books written before no stock movement could be dated after today: a kit built on a day after today blocks its
kit and its parts until that day, and the build cannot be undone before that day."""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup

TODAY = "2026-10-01"
AHEAD = "2027-10-01"


@pytest.fixture
def books(monkeypatch):
    """Books in USD, today 1 Oct 2026, 13 Widgets on hand, and one Kit A built from one Widget on a day a year ahead,
    as the books of an older release would hold it."""
    monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        post(eng, owner, "set_up_company", {
            "name": "Kit Ahead Test Co", "currency": "USD", "fiscal_year_start_month": 1, "date_order": "MDY",
            "time_zone": "UTC", "books_start": "2026-09-01"})
        post(eng, owner, "add_customer", {"name": "Alpha LLC"})
        post(eng, owner, "add_item", {"name": "Widget", "price": "100.00", "kind": "stock"})
        post(eng, owner, "record_opening_stock", {"lines": [
            {"item": "Widget", "warehouse": "Main Warehouse", "quantity": "13", "rate": "40.00"}]})
        post(eng, owner, "switch_on_plugin", {"plugin": "manufacturing"})
        post(eng, owner, "add_item", {"name": "Kit A", "unit": "each", "price": "250.00", "kind": "stock"})
        post(eng, owner, "mfg_bom_save", {"finished_item": "Kit A", "warehouse": "Main Warehouse",
                                          "lines": [{"component": "Widget", "qty": "1"}]})
        # the books of the older release: the day rule is off while the build is written
        monkeypatch.setenv("ERPCLAW_TODAY", AHEAD)
        post(eng, owner, "build_kit", {"item": "Kit A", "quantity": "2", "warehouse": "Main Warehouse",
                                       "date": AHEAD})
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def post(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def refused(eng, owner, action, fields):
    got = door.act(eng, action, fields, owner)
    assert got["kind"] != "card", got
    return got


def held(eng, owner, item):
    got = door.act(eng, "list_stock", {"item": item}, owner)
    assert got["kind"] == "read", got
    return {a["what"]: a["value"] for a in got["amounts"] if a["of"] == f"{item} @ Main Warehouse"}["on_hand"]


def number_of_build(eng):
    from sqlalchemy import text
    with eng.connect() as conn:
        return conn.execute(text("select number from mfg_kit_build")).scalar_one()


def test_a_kit_built_ahead_blocks_its_parts_and_its_kit_until_that_day(books):
    eng, owner = books
    assert (held(eng, owner, "Widget"), held(eng, owner, "Kit A")) == ("11", "2")
    sale = refused(eng, owner, "create_invoice", {"customer": "Alpha LLC", "submit": True,
                                                 "items": [{"item": "Widget", "quantity": "1", "no_tax": True}]})
    kit_sale = refused(eng, owner, "create_invoice", {"customer": "Alpha LLC", "submit": True,
                                                     "items": [{"item": "Kit A", "quantity": "1", "no_tax": True}]})
    off = refused(eng, owner, "write_off_stock", {"item": "Widget", "quantity": "1", "reason": "broken"})
    assert (sale["code"], kit_sale["code"], off["code"]) == ("backdated",) * 3, (sale, kit_sale, off)
    assert (held(eng, owner, "Widget"), held(eng, owner, "Kit A")) == ("11", "2")


def test_a_kit_built_ahead_cannot_be_unbuilt_before_that_day(books):
    eng, owner = books
    number = number_of_build(eng)
    # with no date the unbuild is dated today, before the build; dated on the build's day it is a day ahead
    asks = (({"build": number, "quantity": "1"}, "backdated"),
            ({"build": number, "quantity": "1", "date": AHEAD}, "future_date"))
    for fields, code in asks:
        got = refused(eng, owner, "unbuild_kit", fields)
        assert got["code"] == code, got
    assert (held(eng, owner, "Widget"), held(eng, owner, "Kit A")) == ("11", "2")
