"""A file kind's column map and its typed cells.

Each kind gives its vocabulary: its field names, each required or not, each
with its cell type. The model names the map from the header read, as a tool
field; code checks the map and parses each cell. Keys match header cells
exactly, as written: code never guesses a column from a header word.

Cell types: text with a length, exact decimal, date, whole number, one of
listed words. Each cell failure is an `import_row` refusal with the file's
line number. An empty cell parses as nothing for an optional field and
refuses for a required one.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.integration import link_external
from erpclaw_core.masters import create_party
from erpclaw_core.money import MoneyError, to_amount

from .csv_file import CsvFile, ParsedFile, Row

TEXT, DECIMAL, DATE, INTEGER, CHOICE = "text", "decimal", "date", "integer", "choice"
WHOLE, WORD = "whole", "word"
_WHOLES = frozenset({INTEGER, WHOLE})
_WORDS = frozenset({CHOICE, WORD})

# Why the books filled in the date format, as the bank import names them.
READ_FROM_FILE = "read_from_file"
BOOKS_DATE_ORDER = "books_date_order"
ISO_FORMAT = "%Y-%m-%d"
_INTEGER_RE = re.compile(r"[0-9]+")
_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
NEGATIVE_TEXT = ". A negative open amount is a credit; enter it by hand."


@dataclass(frozen=True)
class Field:
    """One vocabulary field: its name, its kind (`text`, `decimal`, `date`,
    `whole`, `word`), whether the map must name it, a text length, and a
    word's listed words."""

    name: str
    kind: str
    required: bool = True
    length: int | None = None
    words: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.words is not None and not isinstance(self.words, tuple):
            object.__setattr__(self, "words", tuple(self.words))


@dataclass(frozen=True)
class TypedRow:
    """One data row's typed values, keyed by field name: text and word as
    `str` (a word in its listed form), decimal as `Decimal`, date as `date`,
    whole as `int`, an empty optional cell as nothing."""

    number: int
    values: dict[str, object]


@dataclass(frozen=True)
class TypedRows:
    """A file's typed rows and the date format the card fills in: the chosen
    format when the file maps a date field and no format was sent, else
    nothing."""

    rows: tuple[TypedRow, ...]
    date_format: str | None


@dataclass(frozen=True)
class FieldSpec:
    """One vocabulary field: whether the map must name it, and its cell type.

    A text field takes `length` and the `label` the over-length text names
    ("the customer name"). A choice field takes its `words`. A decimal field
    takes the `negative` words after "is negative" (the default says a
    negative open amount is a credit; a kind with its own meaning passes its
    own, for example "; put it in the other column.").
    """

    required: bool
    type: str
    length: int = 0
    label: str = ""
    words: tuple[str, ...] = ()
    negative: str = NEGATIVE_TEXT


@dataclass(frozen=True)
class Vocabulary:
    """A file kind's fields in order: `kind` is the word the map refusals
    name ("customers": "a customers file")."""

    kind: str
    fields: dict[str, FieldSpec]


def _vocabulary_fields(vocabulary: Vocabulary | Mapping[str, Field]) -> Mapping:
    """The vocabulary's fields, whether it is a `Vocabulary` or a plain map
    of field names to `Field`."""
    if isinstance(vocabulary, Vocabulary):
        return vocabulary.fields
    return vocabulary


def _vocabulary_kind(vocabulary: Vocabulary | Mapping[str, Field]) -> str | None:
    """The word the map refusals name, or nothing for a plain map."""
    if isinstance(vocabulary, Vocabulary):
        return vocabulary.kind
    return None


def check_map(vocabulary: Vocabulary | Mapping[str, Field],
              header: tuple[str, ...] | list[str],
              column_map: Mapping[str, str]) -> dict[str, str] | None:
    """The map checked against the header and the vocabulary, in order: a key
    the file lacks, a value that is no field, a field mapped twice, a
    required field not mapped."""
    fields = _vocabulary_fields(vocabulary)
    kind = _vocabulary_kind(vocabulary)
    for key in column_map:
        if key not in header:
            raise Refusal(f"Row 1 has no column {key}; the map names columns that the file lacks.",
                          "import_map_unknown", field="column_map")
    for value in column_map.values():
        if value not in fields:
            names = ", ".join(fields)
            if kind is None:
                raise Refusal(f"{value} is not a field of this file. The fields are: {names}.",
                              "import_map_unknown", field="column_map")
            raise Refusal(f"{value} is not a field of a {kind} file. The fields are: {names}.",
                          "import_map_unknown", field="column_map")
    by_field: dict[str, list[str]] = {}
    for key, value in column_map.items():
        by_field.setdefault(value, []).append(key)
    for value, keys in by_field.items():
        if len(keys) > 1:
            names = " and ".join(keys) if len(keys) == 2 else ", ".join(keys[:-1]) + f" and {keys[-1]}"
            count = "Two columns" if len(keys) == 2 else f"{len(keys)} columns"
            raise Refusal(f"{count} map to {value}: {names}.", "import_map_unknown", field="column_map")
    mapped = set(column_map.values())
    for name, spec in fields.items():
        if spec.required and name not in mapped:
            if kind is None:
                raise Refusal(f"The map names no column for {name}; the file needs it.",
                              "import_map_unknown", field="column_map")
            raise Refusal(f"The map names no column for {name}; a {kind} file needs it.",
                          "import_map_unknown", field="column_map")
    if isinstance(vocabulary, Vocabulary):
        return dict(column_map)
    return None


def unused_columns(header: tuple[str, ...] | list[str], column_map: Mapping[str, str]) -> list[str]:
    """The header cells the map leaves out, in file order: the card shows
    them as not used."""
    return [cell for cell in header if cell not in column_map]


def _is_iso_date(cell: str) -> bool:
    """Whether the cell is a valid YYYY-MM-DD date: ISO by its shape, never
    guessed from the values."""
    if _ISO_DATE_RE.fullmatch(cell) is None:
        return False
    try:
        date.fromisoformat(cell)
    except ValueError:
        return False
    return True


def _default_date_format(ctx: Ctx) -> str:
    if ctx.date_order == "MDY":
        return "%m/%d/%Y"
    if ctx.date_order == "DMY":
        return "%d/%m/%Y"
    return ISO_FORMAT


@dataclass(frozen=True)
class DateFormat:
    """The date format the card filled in: the value, its why code and the
    sentence the card shows."""

    value: str
    why: str
    text: str


def _date_fields(fields: Mapping, column_map: Mapping[str, str]) -> set[str]:
    """The mapped field names whose type is a date."""
    wanted = set()
    for name, spec in fields.items():
        kind = spec.kind if isinstance(spec, Field) else spec.type
        if kind == DATE:
            wanted.add(name)
    return wanted & set(column_map.values())


def _first_date_cell(header: tuple[str, ...] | list[str], column_map: Mapping[str, str],
                     rows: tuple | list, date_fields: set[str]) -> str | None:
    """The first non-empty mapped date cell of the file, in file order."""
    columns = [column for column, field in column_map.items() if field in date_fields]
    for row in rows:
        cells = row.cells
        for column in columns:
            if isinstance(cells, dict):
                cell = cells.get(column, "")
            else:
                index = list(header).index(column)
                cell = cells[index] if index < len(cells) else ""
            if cell.strip():
                return cell.strip()
    return None


def _choose_date_format(ctx: Ctx | None, first: str | None) -> tuple[str, DateFormat]:
    """The format for the file's dates, and the filled-in pair: the first
    date cell is YYYY-MM-DD, so ISO, else the books' date order."""
    shown = f" {first}" if first is not None else ""
    if first is not None and _is_iso_date(first):
        value = ISO_FORMAT
        return value, DateFormat(value, READ_FROM_FILE,
                                 f"{value}: you did not send date_format; the file's first date"
                                 f"{shown} is YYYY-MM-DD, so the file is read as ISO.")
    if ctx is None:
        raise ValueError("a date column with no sent format needs the books' date order")
    value = _default_date_format(ctx)
    return value, DateFormat(value, BOOKS_DATE_ORDER,
                             f"{value}: you did not send date_format; the file's first date"
                             f"{shown} is not YYYY-MM-DD, so the books' date order is used.")


def resolve_date_format(ctx: Ctx, vocabulary: Vocabulary, header: tuple[str, ...] | list[str],
                        column_map: dict[str, str], rows: tuple[Row, ...] | list[Row],
                        sent: str | None) -> tuple[str | None, DateFormat | None]:
    """The date format to parse with, and the filled-in pair or nothing.

    A file with no mapped date field takes no format and fills nothing in.
    A sent format is used as sent. Else, as the bank import: the first date
    cell of the file is YYYY-MM-DD, so ISO, else the books' date order.
    """
    date_fields = _date_fields(vocabulary.fields, column_map)
    if not date_fields:
        return None, None
    if sent:
        return sent, None
    first = _first_date_cell(header, column_map, rows, date_fields)
    value, filled = _choose_date_format(ctx, first)
    return value, filled


def _field_kind(spec: Field | FieldSpec) -> str:
    return spec.kind if isinstance(spec, Field) else spec.type


def _field_label(spec: Field | FieldSpec, name: str) -> str:
    if isinstance(spec, Field):
        return f"the {name} value"
    return spec.label or f"the {name} value"


def _field_length(spec: Field | FieldSpec) -> int | None:
    if isinstance(spec, Field):
        return spec.length
    return spec.length


def _field_words(spec: Field | FieldSpec) -> tuple[str, ...]:
    words = spec.words if isinstance(spec, Field) else spec.words
    return tuple(words or ())


def _field_negative(spec: Field | FieldSpec) -> str:
    if isinstance(spec, Field):
        return NEGATIVE_TEXT
    return spec.negative


def _typed_value(spec: Field | FieldSpec, name: str, row_no: int, text: str, *,
                 ctx: Ctx | None, date_format: str | None) -> str | Decimal | date | int | None:
    """One stripped cell's typed value, or nothing for an empty optional
    cell. Each failure is an `import_row` refusal with the file's line
    number."""
    if not text:
        if spec.required:
            raise Refusal(f"Row {row_no}: {_field_label(spec, name)} is empty.", "import_row",
                          field="file")
        return None
    kind = _field_kind(spec)
    if kind == TEXT:
        length = _field_length(spec)
        if length is not None and len(text) > length:
            raise Refusal(f"Row {row_no}: {_field_label(spec, name)} is over "
                          f"{length} characters.", "import_row", field="file")
        return text
    if kind == DECIMAL:
        cleaned = text.replace(",", "").replace(" ", "")
        if cleaned.startswith("-"):
            raise Refusal(f"Row {row_no}: {text} is negative{_field_negative(spec)}", "import_row",
                          field="file")
        if ctx is None:
            raise ValueError(f"a decimal cell for {name} needs the books currency")
        try:
            return to_amount(cleaned, ctx.currency)
        except MoneyError:
            raise Refusal(f"Row {row_no}: {text} is not an amount.", "import_row",
                          field="file") from None
    if kind == DATE:
        if date_format is None:
            raise ValueError(f"a date cell for {name} has no date format; resolve it first")
        try:
            return datetime.strptime(text, date_format).date()
        except ValueError:
            raise Refusal(f"Row {row_no}: {text} is not a date.", "import_row",
                          field="file") from None
    if kind in _WHOLES:
        if _INTEGER_RE.fullmatch(text) is None:
            raise Refusal(f"Row {row_no}: {text} is not a whole number.", "import_row", field="file")
        return int(text)
    for word in _field_words(spec):
        if text.casefold() == word.casefold():
            return word
    raise Refusal(f"Row {row_no}: {text} is not one of: {', '.join(_field_words(spec))}.", "import_row",
                  field="file")


def typed_rows(ctx: Ctx | None, csv_file: CsvFile | ParsedFile,
               vocabulary: Vocabulary | Mapping[str, Field],
               column_map: Mapping[str, str], *,
               date_format: str | None = None) -> TypedRows:
    """Each data row's cells as field values, through the map and the types.

    A sent format parses the dates as sent; else, when the file maps a date
    field, the first date cell of the file is YYYY-MM-DD, so ISO, else the
    books' date order, and the chosen format is the filled-in pair."""
    fields = _vocabulary_fields(vocabulary)
    header = csv_file.header
    date_fields = _date_fields(fields, column_map)
    filled: str | None = None
    if date_fields and not date_format:
        first = _first_date_cell(header, column_map, csv_file.rows, date_fields)
        date_format, _ = _choose_date_format(ctx, first)
        filled = date_format
    typed: list[TypedRow] = []
    for row in csv_file.rows:
        values: dict[str, object] = {}
        for column, name in column_map.items():
            spec = fields[name]
            if isinstance(row.cells, dict):
                cell = row.cells.get(column, "")
            else:
                index = list(header).index(column)
                cell = row.cells[index] if index < len(row.cells) else ""
            values[name] = _typed_value(spec, name, row.number, cell.strip(),
                                        ctx=ctx, date_format=date_format)
        typed.append(TypedRow(row.number, values))
    return TypedRows(tuple(typed), filled)


def parse_cell(spec: FieldSpec, name: str, row_no: int, cell: str, *,
               ctx: Ctx, date_format: str | None) -> str | Decimal | date | int | None:
    """One cell's typed value, or nothing for an empty cell. Each failure is
    an `import_row` refusal with the file's line number."""
    text = cell.strip()
    if not text:
        return None
    return _typed_value(spec, name, row_no, text, ctx=ctx, date_format=date_format)


def parse_row(vocabulary: Vocabulary, header: tuple[str, ...] | list[str], column_map: dict[str, str],
              row_no: int, cells: tuple[str, ...] | list[str], *,
              ctx: Ctx, date_format: str | None) -> dict[str, str | Decimal | date | int | None]:
    """A data row's cells as field values, through the map and the types."""
    values: dict[str, str | Decimal | date | int | None] = {}
    for column, name in column_map.items():
        index = list(header).index(column)
        cell = cells[index] if index < len(cells) else ""
        values[name] = parse_cell(vocabulary.fields[name], name, row_no, cell,
                                  ctx=ctx, date_format=date_format)
    return values


def _linked_name(ctx: Ctx, kind: str, local_id: str) -> str:
    """The name of the record an old id already names, for the refusal."""
    table = m.item if kind == "item" else m.party
    name = ctx.conn.execute(select(table.c.name).where(
        table.c.company_id == ctx.company_id, table.c.id == local_id)).scalar()
    return name if name is not None else f"another {kind}"


def check_old_id_and_link(ctx: Ctx, *, row_no: int, kind: str, source: str, old_id: str,
                          label: str, seen: dict[str, str] | None = None,
                          local_id: str | None = None) -> None:
    """An old id checked against the file and the books, and linked at commit.

    At plan time (no `local_id`): the id twice in the file, or already naming
    a record of this kind from the same source, refuses as the row; else it is
    kept in `seen` (the kind passes one map for the whole file). At commit the
    kind passes the new record's id instead: the books check runs again and
    the id is linked to it, and the file check is skipped, so the commit may
    reuse the plan's map. `kind` is the record word (`customer`, `supplier`,
    `item`); `label` is the row's name, as the refusal names it.
    """
    if seen is None:
        seen = {}
    if local_id is None and old_id in seen:
        raise Refusal(f"Row {row_no}: old id {old_id} already names {seen[old_id]}.",
                      "import_row", field="file")
    taken = ctx.conn.execute(select(m.external_ref.c.local_id).where(
        m.external_ref.c.company_id == ctx.company_id,
        m.external_ref.c.external_system == source,
        m.external_ref.c.object_type == kind,
        m.external_ref.c.external_id == old_id)).scalar()
    if taken is not None and taken != local_id:
        raise Refusal(f"Row {row_no}: old id {old_id} already names {_linked_name(ctx, kind, taken)}.",
                      "import_row", field="file")
    seen[old_id] = label
    if local_id is not None and taken is None:
        link_external(ctx, source, kind, local_id, old_id)


def add_party(ctx: Ctx, kind: str, name: str, *, file: str, email: str | None = None,
              city: str | None = None, payment_days: int | None = None, code: str | None = None,
              phone: str | None = None, tax_number: str | None = None,
              currency: str | None = None) -> str:
    """A party added as the hand card adds one: the party row, then the audit
    row `add_customer` or `add_supplier`, with the file's name in its detail.
    Returns the new party's id. The payment days and the supplier-only fields
    ride the party writer's own keywords; only the fields the row names are
    sent."""
    extra: dict[str, object] = {}
    if payment_days is not None:
        extra["payment_days"] = payment_days
    if code is not None:
        extra["code"] = code
    if phone is not None:
        extra["phone"] = phone
    if tax_number is not None:
        extra["tax_number"] = tax_number
    if currency is not None:
        extra["currency"] = currency
    pid = create_party(ctx, kind, name, email, city, **extra)
    audit(ctx, f"add_{kind}", "party", pid, detail={
        "name": name, "email": email, "city": city, **extra, "file": file})
    return pid
