"""The move takes one first day: the day the books start, in any order of the files."""
from __future__ import annotations

from datetime import date

from conftest import drop_everything
from erpclaw_core import door
from move_day_flow import (STOCK_CSV, STOCK_MAP, TB_MAP, TB_WITH_STOCK, add_stock_item, day_books,
                           held_on, import_balances, import_stock, make_books, pay, post_ordinary,
                           posting_days, undo_posting)
from move_in_support import hold_csv
from movein_flow import verify

assert day_books is not None  # the shared books fixture, used by the tests below


def _sign_off(eng, owner) -> None:
    pay(eng, owner, "movein_sign_off", {})


def _tied(eng, owner) -> None:
    _sign_off(eng, owner)
    read = verify(eng, owner)
    assert read["data"]["matches"] is True, read["text"]
    assert read["data"]["clearing"] == "0.00"
    assert read["data"]["stock_books"] == "1500.00"


def _all_on(eng, start: date) -> None:
    days = posting_days(eng)
    assert days["stock_opening"] == {start}
    assert days["opening"] == {start}


def test_stock_then_balances_both_post_on_the_first_day(day_books):
    eng, owner, start = day_books
    add_stock_item(eng, owner)
    import_stock(eng, owner)
    import_balances(eng, owner)
    _all_on(eng, start)
    _tied(eng, owner)


def test_balances_then_stock_both_post_on_the_first_day(day_books):
    eng, owner, start = day_books
    add_stock_item(eng, owner)
    import_balances(eng, owner)
    import_stock(eng, owner)
    _all_on(eng, start)
    _tied(eng, owner)


def test_one_card_for_both_posts_on_the_first_day(day_books):
    eng, owner, start = day_books
    add_stock_item(eng, owner)
    card = door.act(eng, "record_opening_position", {
        "bank_lines": [{"amount": "10000.00"}],
        "stock_lines": [{"item": "Copper Wire", "warehouse": "Main Warehouse",
                         "quantity": "100", "rate": "15.00"}]}, owner)
    assert card["kind"] == "card", card
    assert any(f"{start.day} {start:%b %Y}" in str(row["value"]) for row in card["rows"]
               if row["label"] == "Date")
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    days = posting_days(eng)
    assert days["opening"] == {start}


def test_the_stock_card_names_the_first_day_of_the_books(day_books):
    eng, owner, start = day_books
    add_stock_item(eng, owner)
    hold_csv(eng, owner["name"], "stock.csv", STOCK_CSV)
    card = door.act(eng, "import_movein_stock", {
        "file": "stock.csv", "source": "spreadsheet", "column_map": STOCK_MAP}, owner)
    assert card["kind"] == "card", card
    posting = next(row for row in card["rows"] if row["label"] == "Posting")
    assert posting["value"].startswith(f"The stock posts on {start.day} {start:%b %Y} against")
    typed = door.act(eng, "record_opening_stock", {"lines": [{
        "item": "Copper Wire", "warehouse": "Main Warehouse", "quantity": "1", "rate": "1.00"}]}, owner)
    assert typed["kind"] == "card", typed
    date_row = next(row for row in typed["rows"] if row["label"] == "Date")
    assert f"{start.day} {start:%b %Y}" in date_row["value"]


def test_old_books_with_stock_on_the_first_of_january_take_their_balances(monkeypatch):
    """Stock that an older version dated on 1 January stays there; balances on the books' first day come in."""
    eng, owner = make_books(monkeypatch, "2026-10-01")
    try:
        post_ordinary(eng, date(2026, 1, 1), "stock_opening",
                      [("1300", "1500.00", "0"), ("1910", "0", "1500.00")])
        undone = post_ordinary(eng, date(2026, 1, 1), "stock_opening",
                               [("1300", "70.00", "0"), ("1910", "0", "70.00")])
        undo_posting(eng, undone, date(2026, 1, 15))
        import_balances(eng, owner)
        days = posting_days(eng)
        assert days["opening"] == {date(2026, 10, 1)}
        assert days["stock_opening"] == {date(2026, 1, 1)}
        assert held_on(eng, "1300") == 1500
    finally:
        drop_everything(eng)
        eng.dispose()


def test_other_entries_before_the_first_day_still_refuse_the_balances(monkeypatch):
    eng, owner = make_books(monkeypatch, "2026-10-01")
    try:
        post_ordinary(eng, date(2026, 1, 5), "journal", [("1100", "5.00", "0"), ("3900", "0", "5.00")])
        hold_csv(eng, owner["name"], "tb.csv", TB_WITH_STOCK)
        card = door.act(eng, "import_movein_balances", {
            "file": "tb.csv", "source": "spreadsheet", "column_map": TB_MAP}, owner)
        if card["kind"] == "card":
            done = door.approve(eng, card["card_id"], card["digest"], owner)
            assert done["kind"] != "posted", done
            assert "cannot come after entries dated before it" in done["text"]
        else:
            assert "cannot come after entries dated before it" in card["text"], card
    finally:
        drop_everything(eng)
        eng.dispose()
