"""A count sheet in books whose currency has three places, through the door: a whole difference between two counts
with places is shown as typed, and the card passes its own check."""
from decimal import Decimal

from conftest import empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import company_ctx
from erpclaw_stock import service as stock


def _kwd_books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    setup.create_own_books(eng)
    db.mark_demo(eng, db.EVAL_MARK)
    owner = door.person(eng)
    card = door.act(eng, "set_up_company", {
        "name": "Gulf Wire Co", "currency": "KWD", "fiscal_year_start_month": 1, "date_order": "DMY",
        "time_zone": "UTC", "books_start": "2025-01-01"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(eng, card["card_id"], card["digest"], owner)["kind"] == "posted"
    from erpclaw_core import masters

    with eng.begin() as conn:
        ctx = company_ctx(conn)
        stock.create_warehouse(ctx, "Main Warehouse", default=True)
        item = masters.create_item(ctx, "Copper Wire", Decimal("5.000"), "metre")
        stock.make_stock_item(ctx, item, "moving_average")
    for name, fields in (("record_opening_stock", {"lines": [
            {"item": "Copper Wire", "warehouse": "Main Warehouse", "quantity": "10.625", "rate": "5.000"}]}),
                         ("plan_stock_count", {"warehouse": "Main Warehouse"})):
        card = door.act(eng, name, fields, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
    return eng, owner, posted["data"]["number"]


def _sheet(monkeypatch, counted: str):
    eng, owner, number = _kwd_books(monkeypatch)
    try:
        card = door.act(eng, "record_count_sheet", {"plan": number, "lines": [
            {"item": "Copper Wire", "quantity": counted}]}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        return card
    finally:
        eng.dispose()


def _line(card) -> str:
    return next(row["value"] for row in card["rows"] if row["label"] == "Copper Wire")


def test_a_whole_loss_between_counts_with_places_is_shown_as_typed(monkeypatch):
    line = _line(_sheet(monkeypatch, "9.625"))
    assert line.startswith("books 10.625, counted 9.625, difference -1 metre, value 5.000 KWD")


def test_a_whole_gain_between_counts_with_places_is_shown_as_typed(monkeypatch):
    line = _line(_sheet(monkeypatch, "11.625"))
    assert line.startswith("books 10.625, counted 11.625, difference 1 metre, value 5.000 KWD")
