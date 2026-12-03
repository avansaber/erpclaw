"""The card frame: the lines every import card starts with, the first rows and
the book line of a file that posts nothing. No books."""
from __future__ import annotations

from erpclaw_core.contracts import Shown

from erpclaw_move_in import card
from erpclaw_move_in.csv_file import Row


def _rows(count: int) -> list[Row]:
    return [Row(number, (f"Name {number}",)) for number in range(2, 2 + count)]


def test_head_lines_name_file_kind_source_map_and_count():
    sh = Shown("USD")
    card.head(sh, file="buyers.csv", kind="customers", source="spreadsheet",
              column_map={"Customer": "customer", "Email": "email"},
              header=("Customer", "Email", "City"), count=3)
    assert sh.card().as_dict()["lines"] == [
        ["File", "buyers.csv"], ["Kind", "customers"], ["Source", "spreadsheet"],
        ["Column map", "Customer to customer, Email to email; not used: City"],
        ["Rows", "3 rows"]]


def test_head_with_every_column_used_names_no_leftover():
    sh = Shown("USD")
    card.head(sh, file="buyers.csv", kind="customers", source="spreadsheet",
              column_map={"Customer": "customer"}, header=("Customer",), count=1)
    assert sh.card().as_dict()["lines"][-2:] == [
        ["Column map", "Customer to customer"], ["Rows", "1 row"]]


def test_rows_label_each_line_with_its_file_number():
    sh = Shown("USD")
    card.rows(sh, _rows(3), lambda row: row.cells[0])
    assert sh.card().as_dict()["lines"] == [
        ["Row 2", "Name 2"], ["Row 3", "Name 3"], ["Row 4", "Name 4"]]


def test_rows_past_twenty_name_how_many_more():
    sh = Shown("USD")
    card.rows(sh, _rows(32), lambda row: row.cells[0])
    lines = sh.card().as_dict()["lines"]
    assert [label for label, _ in lines[:20]] == [f"Row {n}" for n in range(2, 22)]
    assert lines[20] == ["More", "and 12 more rows"]


def test_exactly_twenty_rows_name_no_more_line():
    sh = Shown("USD")
    card.rows(sh, _rows(20), lambda row: row.cells[0])
    lines = sh.card().as_dict()["lines"]
    assert len(lines) == 20
    assert lines[-1][0] == "Row 21"


def test_nothing_posted_books_one_line_with_no_amount():
    sh = Shown("USD")
    card.nothing_posted(sh)
    made = sh.card().as_dict()
    assert made["books"] == ["Nothing is posted."]
    assert made["amounts"] == []


def test_shared_field_words():
    assert card.FILE_DESCRIPTION == ("The held file's name, exactly as the person dropped it. "
                                     "Call movein_file_header first.")
    assert card.SOURCE_DEFAULT == "spreadsheet"
    assert "QuickBooks" in card.SOURCE_DESCRIPTION
    assert "movein_file_header" in card.COLUMN_MAP_DESCRIPTION
    assert card.file_field().description == card.FILE_DESCRIPTION
    assert card.column_map_field().description == card.COLUMN_MAP_DESCRIPTION
