"""A bank statement with no date format named reads ISO dates in every books date order.

With no `date_format`, the format is chosen once per file, from its first
non-empty date cell: a valid YYYY-MM-DD cell reads the whole file as
%Y-%m-%d, otherwise the books' order. A named `date_format` always wins.
"""
from __future__ import annotations

import pytest

from conftest import drop_everything, empty_books

from erpclaw_core import db, door, setup

# The books' date orders. None is the unset order, whose default is %Y-%m-%d
# (the YMD branch of the import's default).
ORDERS = ["MDY", "DMY", None]
ORDER_IDS = ["MDY", "DMY", "YMD"]

# 5 Jan 2026 written in each books' own order.
OWN_CELL = {"MDY": "01/05/2026", "DMY": "05/01/2026", None: "2026-01-05"}

ISO_TWO_LINES = ("date,amount,description,reference\n"
                 "2026-01-05,270.00,Bright Dental payment,PAY-7\n"
                 "2026-01-12,-250.00,City Power bill,SPAY-1\n")


def _books(date_order):
    eng = empty_books()
    setup.create_company(eng, "Iso Dates Co", date_order=date_order)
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


def _approve(eng, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _rows(card):
    return {row["label"]: row for row in card["rows"]}


@pytest.mark.parametrize("order", ORDERS, ids=ORDER_IDS)
def test_iso_csv_imports_without_date_format(make_books, order):
    eng, owner = make_books(order)
    card = door.act(eng, "import_statement",
                    {"account": "1120", "file_name": "january.csv", "content": ISO_TWO_LINES},
                    owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Lines"]["value"] == "2 lines, 2026-01-05 to 2026-01-12"
    assert rows["Total"]["value"] == "20.00 USD"
    assert rows["Line 1"]["value"] == "2026-01-05 270.00 Bright Dental payment"
    assert rows["Line 2"]["value"] == "2026-01-12 -250.00 City Power bill"
    posted = door.approve(eng, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == ("Imported 2 lines from january.csv into 1120 Savings ··4421. "
                              "Total 20.00.")
    assert posted["data"] == {"name": "january.csv", "lines": 2, "total": "20.00"}


@pytest.mark.parametrize("order", ORDERS, ids=ORDER_IDS)
def test_books_own_order_imports_without_date_format(make_books, order):
    eng, owner = make_books(order)
    content = f"date,amount\n{OWN_CELL[order]},10.00\n"
    card = door.act(eng, "import_statement",
                    {"account": "1120", "file_name": "own.csv", "content": content}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Line 1"]["value"] == "2026-01-05 10.00"
    posted = _approve(eng, owner, card)
    assert posted["data"] == {"name": "own.csv", "lines": 1, "total": "10.00"}


@pytest.mark.parametrize("order", ORDERS, ids=ORDER_IDS)
def test_named_date_format_wins_over_iso_first_cell(make_books, order):
    eng, owner = make_books(order)
    refused = door.act(eng, "import_statement",
                       {"account": "1120", "file_name": "january.csv",
                        "content": ISO_TWO_LINES, "date_format": "%m/%d/%Y"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_unreadable"), refused
    assert refused["text"] == "Row 2 of january.csv cannot be read: bad date."


def test_named_date_format_wins_over_books_order(make_books):
    eng, owner = make_books("DMY")
    content = "date,amount\n01/05/2026,10.00\n"
    unnamed = door.act(eng, "import_statement",
                       {"account": "1120", "file_name": "plain.csv", "content": content},
                       owner)
    assert unnamed["kind"] == "card", unnamed
    assert _rows(unnamed)["Line 1"]["value"] == "2026-05-01 10.00"
    named = door.act(eng, "import_statement",
                     {"account": "1120", "file_name": "named.csv", "content": content,
                      "date_format": "%m/%d/%Y"}, owner)
    assert named["kind"] == "card", named
    assert _rows(named)["Line 1"]["value"] == "2026-01-05 10.00"

    eng, owner = make_books("MDY")
    content = "date,amount\n05/01/2026,10.00\n"
    unnamed = door.act(eng, "import_statement",
                       {"account": "1120", "file_name": "plain.csv", "content": content},
                       owner)
    assert unnamed["kind"] == "card", unnamed
    assert _rows(unnamed)["Line 1"]["value"] == "2026-05-01 10.00"
    named = door.act(eng, "import_statement",
                     {"account": "1120", "file_name": "named.csv", "content": content,
                      "date_format": "%d/%m/%Y"}, owner)
    assert named["kind"] == "card", named
    assert _rows(named)["Line 1"]["value"] == "2026-01-05 10.00"


@pytest.mark.parametrize("order", ORDERS, ids=ORDER_IDS)
def test_iso_first_then_other_order_refuses_naming_row(make_books, order):
    eng, owner = make_books(order)
    content = "date,amount\n2026-01-05,10.00\n01/06/2026,20.00\n"
    refused = door.act(eng, "import_statement",
                       {"account": "1120", "file_name": "mixed.csv", "content": content},
                       owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_unreadable"), refused
    assert refused["text"] == "Row 3 of mixed.csv cannot be read: bad date."


@pytest.mark.parametrize("order", ["MDY", "DMY"], ids=["MDY", "DMY"])
def test_books_order_first_then_iso_refuses_naming_row(make_books, order):
    # On YMD books the books' order is ISO itself, so this case cannot arise there.
    eng, owner = make_books(order)
    content = f"date,amount\n{OWN_CELL[order]},10.00\n2026-01-06,20.00\n"
    refused = door.act(eng, "import_statement",
                       {"account": "1120", "file_name": "mixed.csv", "content": content},
                       owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_unreadable"), refused
    assert refused["text"] == "Row 3 of mixed.csv cannot be read: bad date."


def test_blank_lines_before_first_date_still_detect_iso(make_books):
    eng, owner = make_books("MDY")
    content = "date,amount\n\n   \n2026-01-05,10.00\n2026-01-06,20.00\n"
    card = door.act(eng, "import_statement",
                    {"account": "1120", "file_name": "gappy.csv", "content": content}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Lines"]["value"] == "2 lines, 2026-01-05 to 2026-01-06"
    posted = _approve(eng, owner, card)
    assert posted["data"] == {"name": "gappy.csv", "lines": 2, "total": "30.00"}


def test_alternate_date_header_detects_iso(make_books):
    eng, owner = make_books("MDY")
    card = door.act(eng, "import_statement",
                    {"account": "1120", "file_name": "posting.csv",
                     "content": "Posting Date,Amount\n2026-01-05,10.00\n"}, owner)
    assert card["kind"] == "card", card
    assert _rows(card)["Line 1"]["value"] == "2026-01-05 10.00"


def test_invalid_iso_shape_falls_back_to_books_order(make_books):
    eng, owner = make_books("MDY")
    refused = door.act(eng, "import_statement",
                       {"account": "1120", "file_name": "bad.csv",
                        "content": "date,amount\n2026-13-01,10.00\n"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "statement_unreadable"), refused
    assert refused["text"] == "Row 2 of bad.csv cannot be read: bad date."
