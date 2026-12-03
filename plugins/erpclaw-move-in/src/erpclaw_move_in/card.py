"""The lines every import card starts with, and the kinds' shared field words.

The card shows the file, the kind, the source, the column map with the
columns not used, and the row count; then the first rows in file order, each
labelled with its file line; then the kind's own figures and books lines.
A file that posts nothing books one line: "Nothing is posted."
"""
from __future__ import annotations

from typing import Callable

from pydantic import Field

from erpclaw_core.contracts import Shown

from .column_map import TypedRow, unused_columns
from .csv_file import CsvRow, Row

FILE_DESCRIPTION = "The held file's name, exactly as the person dropped it. Call movein_file_header first."
SOURCE_DESCRIPTION = "A QuickBooks export is a spreadsheet too: save it as CSV and map its columns."
SOURCE_DEFAULT = "spreadsheet"
COLUMN_MAP_DESCRIPTION = ("Each column header you use, exactly as movein_file_header gave it, "
                          "to one field of this file kind.")

CARD_ROWS = 20


def file_field():
    """A fresh `file` field for an import's input: the held file's name."""
    return Field(min_length=1, max_length=200, description=FILE_DESCRIPTION)


def column_map_field():
    """A fresh `column_map` field for an import's input: 1 to 30 entries."""
    return Field(min_length=1, max_length=30, description=COLUMN_MAP_DESCRIPTION)


def head(sh: Shown, *, file: str, kind: str, source: str,
         column_map: dict[str, str], header: tuple[str, ...] | list[str], count: int) -> None:
    """The lines every import card starts with: file, kind, source, the map
    with the columns not used, and the row count."""
    sh.line("File", file)
    sh.line("Kind", kind)
    sh.line("Source", source)
    pairs = ", ".join(f"{key} to {value}" for key, value in column_map.items())
    left = unused_columns(header, column_map)
    sh.line("Column map", pairs if not left else f"{pairs}; not used: {', '.join(left)}")
    sh.line("Rows", f"{count} {'row' if count == 1 else 'rows'}")


def rows(sh: Shown, rows: tuple[Row | CsvRow | TypedRow, ...] | list[Row | CsvRow | TypedRow],
         render: Callable[[Row | CsvRow | TypedRow], str]) -> None:
    """The first rows in file order, each a line labelled "Row n", then how
    many more the file holds."""
    for row in rows[:CARD_ROWS]:
        sh.line(f"Row {row.number}", render(row))
    if len(rows) > CARD_ROWS:
        sh.line("More", f"and {len(rows) - CARD_ROWS} more rows")


def nothing_posted(sh: Shown) -> None:
    """The book line of a file that posts nothing, with no amount."""
    sh.book("Nothing is posted.")
