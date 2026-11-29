"""A CSV import with no date_format shows the format the books used on the card.

With no `date_format` chooses the format from the file's first non-empty
date cell. The card lists that choice under `filled_in` as `date_format`, with
one of two reasons: `read_from_file` (the first date is YYYY-MM-DD, so the file
is read as ISO) or `books_date_order` (it is not, so the books' own order is
used). A sent `date_format` fills nothing; OFX and QBO files fill nothing.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from conftest import drop_everything, empty_books

from erpclaw_core import db, door, setup

FIXTURES = Path(__file__).parent / "fixtures"
OFX = (FIXTURES / "statement.ofx").read_text()
QBO = (FIXTURES / "statement.qbo").read_text()

# The books' date orders. None is the unset order, whose default is %Y-%m-%d.
ORDERS = ["MDY", "DMY", None]
ORDER_IDS = ["MDY", "DMY", "YMD"]
BOOKS_FORMAT = {"MDY": "%m/%d/%Y", "DMY": "%d/%m/%Y", None: "%Y-%m-%d"}

ISO_TWO_LINES = ("date,amount,description,reference\n"
                 "2026-01-05,270.00,Bright Dental payment,PAY-7\n"
                 "2026-01-12,-250.00,City Power bill,SPAY-1\n")


def _approve(eng, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _books(date_order):
    eng = empty_books()
    setup.create_company(eng, "Card Format Co", date_order=date_order)
    db.mark_demo(eng)
    owner = door.person(eng)
    for action, fields in (("add_cash_account", {}),
                           ("add_bank_account", {"name": "Savings ··4421",
                                                 "account_no": "··4421"})):
        _approve(eng, owner, door.act(eng, action, fields, owner))
    return eng, owner


@pytest.fixture
def make_books():
    engines = []

    def _make(date_order):
        eng, owner = _books(date_order)
        engines.append(eng)
        return eng, owner

    yield _make
    for eng in engines:
        drop_everything(eng)
        eng.dispose()


def _import(eng, owner, file_name, content, **more):
    return door.act(eng, "import_statement",
                    {"account": "1120", "file_name": file_name, "content": content, **more},
                    owner)


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


@pytest.mark.parametrize("order", ORDERS, ids=ORDER_IDS)
def test_iso_csv_without_format_shows_iso_read_from_file(make_books, order):
    eng, owner = make_books(order)
    card = _import(eng, owner, "january.csv", ISO_TWO_LINES)
    assert card["kind"] == "card", card
    assert card["filled_in"] == [
        {"field": "date_format", "value": "%Y-%m-%d", "why": "read_from_file",
         "text": "%Y-%m-%d: you did not send date_format; the file's first date 2026-01-05 "
                 "is YYYY-MM-DD, so the file is read as ISO."}]
    # The card's fields are what the caller sent, as for every other filled value.
    assert "date_format" not in card["fields"]
    assert _rows(card)["Line 1"] == "2026-01-05 270.00 Bright Dental payment"
    posted = _approve(eng, owner, card)
    assert posted["data"] == {"name": "january.csv", "lines": 2, "total": "20.00"}


@pytest.mark.parametrize("order", ["MDY", "DMY"], ids=["MDY", "DMY"])
def test_books_order_csv_without_format_shows_books_date_order(make_books, order):
    eng, owner = make_books(order)
    cell = {"MDY": "01/05/2026", "DMY": "05/01/2026"}[order]
    card = _import(eng, owner, "own.csv", f"date,amount\n{cell},10.00\n")
    assert card["kind"] == "card", card
    fmt = BOOKS_FORMAT[order]
    assert card["filled_in"] == [
        {"field": "date_format", "value": fmt, "why": "books_date_order",
         "text": f"{fmt}: you did not send date_format; the file's first date {cell} "
                 "is not YYYY-MM-DD, so the books' date order is used."}]
    assert _rows(card)["Line 1"] == "2026-01-05 10.00"
    posted = _approve(eng, owner, card)
    assert posted["data"] == {"name": "own.csv", "lines": 1, "total": "10.00"}


def test_ymd_books_non_iso_first_cell_shows_books_date_order(make_books):
    # 2026-1-5 is not YYYY-MM-DD, so the books' order (ISO on these books) is used and reads it.
    eng, owner = make_books(None)
    card = _import(eng, owner, "short.csv", "date,amount\n2026-1-5,10.00\n")
    assert card["kind"] == "card", card
    assert card["filled_in"] == [
        {"field": "date_format", "value": "%Y-%m-%d", "why": "books_date_order",
         "text": "%Y-%m-%d: you did not send date_format; the file's first date 2026-1-5 "
                 "is not YYYY-MM-DD, so the books' date order is used."}]
    assert _rows(card)["Line 1"] == "2026-01-05 10.00"


@pytest.mark.parametrize("order", ORDERS, ids=ORDER_IDS)
def test_sent_format_fills_nothing(make_books, order):
    eng, owner = make_books(order)
    card = _import(eng, owner, "january.csv", ISO_TWO_LINES, date_format="%Y-%m-%d")
    assert card["kind"] == "card", card
    assert card["filled_in"] == []
    assert card["fields"]["date_format"] == "%Y-%m-%d"
    card = _import(eng, owner, "other.csv", "date,amount\n01/05/2026,10.00\n",
                   date_format="%d/%m/%Y")
    assert card["kind"] == "card", card
    assert card["filled_in"] == []
    assert _rows(card)["Line 1"] == "2026-05-01 10.00"


@pytest.mark.parametrize(("file_name", "content"), [("statement.ofx", OFX),
                                                    ("statement.qbo", QBO)],
                         ids=["OFX", "QBO"])
def test_ofx_and_qbo_fill_nothing(make_books, file_name, content):
    eng, owner = make_books("MDY")
    card = _import(eng, owner, file_name, content)
    assert card["kind"] == "card", card
    assert card["filled_in"] == []


def test_other_format_gives_other_card_digest(make_books):
    # 01/01/2026 reads as the same day in either order: only the format differs.
    eng, owner = make_books("DMY")
    content = "date,amount\n01/01/2026,10.00\n"
    filled = _import(eng, owner, "new-year.csv", content)
    assert filled["kind"] == "card", filled
    assert [(e["field"], e["value"], e["why"]) for e in filled["filled_in"]] == [
        ("date_format", "%d/%m/%Y", "books_date_order")]
    sent = _import(eng, owner, "new-year.csv", content, date_format="%m/%d/%Y")
    assert sent["kind"] == "card", sent
    assert sent["filled_in"] == []
    assert _rows(filled)["Line 1"] == _rows(sent)["Line 1"] == "2026-01-01 10.00"
    assert filled["digest"] != sent["digest"]
