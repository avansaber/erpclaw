"""The shared CSV parse of a move-in file, ported from the bank import.

One file holds at most 200,000 bytes and 500 data rows. The bytes decode
through the core CSV read, UTF-8 with an optional byte-order mark; the
delimiter is a comma, or a tab when the first line holds a tab and no comma.
Each row's number is the line of the file (`csv.reader`'s `line_num`): the
header is Row 1, and a skipped blank line keeps the numbers of the rows after
it. A row whose cells are all blank is skipped. The header cells come back
stripped; each data row keeps its raw cell text keyed by the header cell
exactly as written, and the typed-cell step strips them.

Check order: size, decoding, rows, the key check of every cell, header.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from io import StringIO

from erpclaw_core.common import Refusal
from erpclaw_core.credentials import refuse_cells
from erpclaw_core.files import csv_text

from .held import FORMAT_TEXT, HeldFile

MAX_BYTES = 200_000
MAX_ROWS = 500
BLANK_TEXT = "The file holds no rows."
TOO_LARGE_TEXT = "That file is over 200 KB. Split it into parts of at most 500 rows."


@dataclass(frozen=True)
class CsvRow:
    """One data row of the file: its line number and its raw cells, keyed by
    the header cell exactly as written."""

    number: int
    cells: dict[str, str]


@dataclass(frozen=True)
class CsvFile:
    """A parsed move-in file: the stripped header cells and the data rows."""

    header: tuple[str, ...]
    rows: tuple[CsvRow, ...]
    delimiter: str


@dataclass(frozen=True)
class Row:
    """One data row of the file: its line number and its stripped cells."""

    number: int
    cells: tuple[str, ...]


@dataclass(frozen=True)
class ParsedFile:
    """A parsed move-in file: the stripped header cells and the data rows."""

    header: tuple[str, ...]
    rows: tuple[Row, ...]
    delimiter: str


def _read_rows(text: str, delimiter: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """The header row and each kept data row with its file line; a row whose
    cells are all blank is skipped."""
    reader = csv.reader(StringIO(text), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        header = []
    kept: list[tuple[int, list[str]]] = []
    for cells in reader:
        if all(not cell.strip() for cell in cells):
            continue
        kept.append((reader.line_num, list(cells)))
    return header, kept


def _checked_header(header: list[str]) -> tuple[str, ...]:
    """The stripped header cells; a cell held twice refuses."""
    stripped = tuple(cell.strip() for cell in header)
    seen: set[str] = set()
    for cell in stripped:
        if cell in seen:
            raise Refusal(f"Row 1 holds the column {cell} twice; rename one and drop the file again.",
                          "import_map_unknown", field="file")
        seen.add(cell)
    return stripped


def _decoded(data: bytes) -> tuple[str, str]:
    """The bytes as text and delimiter through the core CSV read; bytes that
    are not UTF-8 are not a CSV."""
    try:
        return csv_text(bytes(data))
    except UnicodeDecodeError:
        raise Refusal(FORMAT_TEXT, "import_format_unknown", field="file") from None


def _parse_bytes(data: bytes, name: str) -> tuple[tuple[str, ...], list[tuple[int, list[str]]], str]:
    """The held bytes parsed for an import: size, decoding, rows, keys, header."""
    if len(bytes(data)) > MAX_BYTES:
        raise Refusal(TOO_LARGE_TEXT, "import_too_large", field="file")
    text, delimiter = _decoded(data)
    try:
        header, kept = _read_rows(text, delimiter)
    except csv.Error:
        raise Refusal(FORMAT_TEXT, "import_format_unknown", field="file") from None
    if not kept:
        raise Refusal(BLANK_TEXT, "import_blank_file", field="file")
    if len(kept) > MAX_ROWS:
        raise Refusal(f"That file holds {len(kept)} rows. Split it into parts of at most 500 rows.",
                      "import_too_many", field="file")
    # Every cell, not only the rows a card shows. Before the header check, whose refusal repeats a column's name.
    refuse_cells(name, header, kept)
    return _checked_header(header), kept, delimiter


def parse_csv(held: HeldFile) -> CsvFile:
    """The held file parsed for an import: size, decoding, rows, keys, header."""
    header, kept, delimiter = _parse_bytes(held.data, held.name)
    rows = tuple(CsvRow(number, {name: (cells[index] if index < len(cells) else "")
                                for index, name in enumerate(header)})
                 for number, cells in kept)
    return CsvFile(header, rows, delimiter)


def parse(data: bytes, name: str = "The file") -> ParsedFile:
    """The held bytes parsed for an import: size, decoding, rows, keys, header. `name` is the file's name, for the
    key check's refusal."""
    header, kept, delimiter = _parse_bytes(data, name)
    rows = tuple(Row(number, tuple(cell.strip() for cell in cells)) for number, cells in kept)
    return ParsedFile(header, rows, delimiter)


def header_of(data: bytes) -> tuple[str, ...]:
    """The first row's stripped cells, with no size or row cap: the header
    read answers the header of any held file, even one no import takes."""
    text, delimiter = _decoded(data)
    try:
        reader = csv.reader(StringIO(text), delimiter=delimiter)
        header = next(reader)
    except StopIteration:
        raise Refusal(BLANK_TEXT, "import_blank_file", field="file") from None
    except csv.Error:
        raise Refusal(FORMAT_TEXT, "import_format_unknown", field="file") from None
    return tuple(cell.strip() for cell in header)
