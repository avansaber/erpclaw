"""The two unit cards as the shipped door cases play them.

Books shaped like the `base` seed (three stock items in `each`): the setup
steps play first through act and approve; the measured act must return a
card and write only its approval row; the approval must post with no ledger
lines and the expected answer data.
"""
from __future__ import annotations

from sqlalchemy import select

from bookdiff import changes, snapshot
from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core import models as m


def _base_like_books():
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    card = door.act(eng, "set_up_company", {
        "name": "Stark Manufacturing", "currency": "USD",
        "fiscal_year_start_month": 1, "date_order": "MDY",
        "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    from erpclaw_core import masters
    from erpclaw_core.common import company_ctx

    for name, rate in (("Copper Wire", "28.00"), ("Circuit Board", "45.00"),
                       ("Motor Housing Unit", "120.00")):
        made = door.act(eng, "add_item", {"name": name, "price": rate, "unit": "each"}, owner)
        assert made["kind"] == "card", made
        assert door.approve(eng, made["card_id"], made["digest"], owner)["kind"] == "posted"
        with eng.begin() as conn:
            ctx = company_ctx(conn)
            item_id = conn.execute(select(m.item.c.id).where(m.item.c.name == name)).scalar_one()
            masters.mark_stock_item(ctx, item_id)
    return eng, owner


def _play(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _subset(expected, actual):
    for key, value in expected.items():
        assert actual[key] == value, (key, actual)


def test_add_unit_case_on_seed_like_books():
    eng, owner = _base_like_books()
    try:
        before = snapshot(eng)
        card = door.act(eng, "add_unit", {"name": "Box", "category": "Count", "factor": "1"},
                        owner)
        assert card["kind"] == "card", card
        assert set(changes(before, snapshot(eng))) == {"approval"}
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        assert posted["ledger"] == []
        _subset({"name": "Box", "category": "Count"}, posted["data"])
    finally:
        drop_everything(eng)
        eng.dispose()


def test_set_item_units_case_on_seed_like_books():
    eng, owner = _base_like_books()
    try:
        _play(eng, owner, "add_unit", {"name": "Box", "category": "each", "factor": "1000"})
        before = snapshot(eng)
        card = door.act(eng, "set_item_units", {"item": "Copper Wire", "purchase_unit": "Box"},
                        owner)
        assert card["kind"] == "card", card
        assert set(changes(before, snapshot(eng))) == {"approval"}
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        assert posted["ledger"] == []
        _subset({"item": "Copper Wire", "purchase_unit": "Box"}, posted["data"])
    finally:
        drop_everything(eng)
        eng.dispose()
