"""Open invoices and open bills from a file, through the opening mode of the sales and purchases services.

One module serves both sides with a side parameter: ``import_movein_open_invoices`` posts one real
invoice per file row, ``import_movein_open_bills`` one real bill per row. Each document posts on the
books' start date against the Temporary Opening account and keeps its original date, due date and old
number in its own fields. One bad row refuses the whole card and nothing is stored.

Check order: the held file, the parse, the column map, the dedup, the sign-off, the one-way check
(the side comes by hand or by file, never both), the period, then each row with its service preview.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import Field, field_validator
from sqlalchemy import select

from erpclaw_core import ledger, masters
from erpclaw_core import models as m
from erpclaw_core import opening_position
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.money import canonical
from erpclaw_core.plugins import call_service
from erpclaw_core.setup import books_start
from erpclaw_core.textkey import text_key

from .batches import check_new_file, record, refuse_if_signed_off
from .card import CARD_ROWS, SOURCE_DESCRIPTION, column_map_field, file_field, head, rows
from .column_map import DATE, DECIMAL, TEXT, DateFormat, FieldSpec, Vocabulary, add_party, check_map
from .column_map import parse_row, resolve_date_format
from .csv_file import MAX_ROWS, parse
from .held import HeldFile, held_file

INVOICES = "invoices"
BILLS = "bills"

_SIDE = {
    INVOICES: {
        "contract": "import_movein_open_invoices",
        "kind": "open_invoices",
        "vocabulary_kind": "customer invoice",
        "party": "customer",
        "parties": "customers",
        "balances": "customer balances",
        "preview_service": "sales.preview_make_invoice",
        "make_service": "sales.make_invoice",
        "party_id_field": "customer_id",
        "document_id_field": "invoice_id",
        "local_kind": "invoice",
        "document": "invoice",
        "one": "open invoice",
        "many": "open invoices",
        "control_role": "receivable",
        "title": "Import open invoices",
    },
    BILLS: {
        "contract": "import_movein_open_bills",
        "kind": "open_bills",
        "vocabulary_kind": "supplier bill",
        "party": "supplier",
        "parties": "suppliers",
        "balances": "supplier balances",
        "preview_service": "purchases.preview_make_bill",
        "make_service": "purchases.make_bill",
        "party_id_field": "supplier_id",
        "document_id_field": "bill_id",
        "local_kind": "bill",
        "document": "bill",
        "one": "open bill",
        "many": "open bills",
        "control_role": "payable",
        "title": "Import open bills",
    },
}

NO_DATE_REASON = {"en": "Each open item posts on the books' start with its dates from the file."}
DATE_FORMAT_DESCRIPTION = ("The CSV date format, e.g. %Y-%m-%d. Leave this out unless the person names it; "
                           "the books use the books date order.")

# The party-map word that adds the file's name as a new party.
NEW_PARTY = "new"

# Service refusals that are about the call, not the row: they reach the card unchanged, never as a row.
_PASSTHROUGH = frozenset({"plugin_not_enabled", "undeclared_service", "service_input", "service_output"})


def _vocabulary(side: str) -> Vocabulary:
    """The file fields of one side: the party, the old number and the amount are required."""
    party = _SIDE[side]["party"]
    return Vocabulary(_SIDE[side]["vocabulary_kind"], {
        party: FieldSpec(True, TEXT, length=200, label=f"the {party} name"),
        "old_number": FieldSpec(True, TEXT, length=40, label="the old number"),
        "original_date": FieldSpec(False, DATE),
        "due_date": FieldSpec(False, DATE),
        "open_amount": FieldSpec(True, DECIMAL),
        "currency": FieldSpec(False, TEXT, length=3, label="the currency"),
        "note": FieldSpec(False, TEXT, length=500, label="the note"),
    })


_VOCABULARY = {INVOICES: _vocabulary(INVOICES), BILLS: _vocabulary(BILLS)}


class PartyMapEntry(Input):
    """One name of the file and the party it means: a party's name in the books, or "new"."""

    file_name: str = Field(min_length=1, max_length=200,
                           description="A name exactly as the file writes it.")
    party: str = Field(min_length=1, max_length=200,
                       description='The party that name means, as the books name it, or "new" to add '
                                   "the file's name as a new one.")


class ImportOpenInvoices(Input):
    """One open-invoices file: the held file, its source, the column map, whether the card adds
    the customers the file names and the books lack, and which customer a file name means."""

    file: str = file_field()
    source: Literal["spreadsheet"] = Field(default="spreadsheet", description=SOURCE_DESCRIPTION)
    column_map: dict[str, str] = column_map_field()
    create_missing: bool = Field(default=False,
                                 description="True adds a customer the file names and the books lack.")
    date_format: str | None = Field(default=None, max_length=40, description=DATE_FORMAT_DESCRIPTION)
    party_map: list[PartyMapEntry] = Field(
        default_factory=list, max_length=MAX_ROWS,
        description='Which customer a name of the file means: the file\'s name and the customer\'s '
                    'name, or "new" to add the file\'s name as a new customer. Leave this out unless '
                    "the person names it.")

    @field_validator("party_map")
    @classmethod
    def one_entry_per_name(cls, entries: list[PartyMapEntry]) -> list[PartyMapEntry]:
        """Each file name once in the map: two entries for one name leave the party unsaid."""
        seen: set[str | None] = set()
        for entry in entries:
            key = text_key(entry.file_name)
            if key in seen:
                raise ValueError(f"the party map names {entry.file_name} twice")
            seen.add(key)
        return entries

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Each open item posts on the books' start, so the call takes no date."""
        return True


class ImportOpenBills(ImportOpenInvoices):
    """One open-bills file: the same fields, for suppliers."""

    create_missing: bool = Field(default=False,
                                 description="True adds a supplier the file names and the books lack.")
    party_map: list[PartyMapEntry] = Field(
        default_factory=list, max_length=MAX_ROWS,
        description='Which supplier a name of the file means: the file\'s name and the supplier\'s '
                    'name, or "new" to add the file\'s name as a new supplier. Leave this out unless '
                    "the person names it.")


@dataclass
class BookLine:
    """One posting line the card shows: the account, the party when the line carries one, the side,
    and the value."""

    number: str
    name: str
    party: str | None
    side: str
    value: Decimal


@dataclass
class PlannedRow:
    """One file row planned: its typed values, the party (none when the card will add it, or when
    the file's name only comes near a party's name), the party's own name when it differs from the
    file's, the near party's name, and the books lines from its service preview, or built as the
    service would post them."""

    number: int
    party_name: str
    party_id: str | None
    old_number: str
    original_date: date
    due_date: date | None
    amount: Decimal
    note: str | None
    books: list[BookLine]
    read_entries: list[tuple[str, str]]
    books_name: str | None = None
    near: str | None = None


@dataclass
class OpenItemsPlan:
    """Everything the card shows and the commit writes, in check order."""

    side: str
    held: HeldFile
    header: tuple[str, ...]
    parsed_rows: tuple
    mapping: dict[str, str]
    filled: DateFormat | None
    period: dict
    start: date
    rows: list[PlannedRow]
    total: Decimal
    newcomers: list[str]
    clearing: dict
    near: list[PlannedRow]


def _day(value: date) -> str:
    """A date as the card writes it: 18 Dec 2025."""
    return f"{value.day} {value:%b %Y}"


def _row_text(number: int, message: str) -> str:
    """A row refusal: the file's line, then the reason, stopped once."""
    text = f"Row {number}: {message}"
    return text if text.endswith((".", "?", "!")) else f"{text}."


def _service_input(spec: dict, party_id: str, amount: Decimal, note: str | None, due: date | None,
                   original: date, old_number: str, currency: str) -> dict:
    """One row's input to the opening mode: the party, one line with the amount and the text, the due
    date, and the opening pair. No posting date: the service posts on the books' start."""
    line: dict = {"amount": canonical(amount, currency), "note": note}
    if spec["local_kind"] == "bill":
        line = {"account_id": None, **line}
    return {spec["party_id_field"]: party_id, "lines": [line],
            "due_date": due.isoformat() if due is not None else None,
            "opening": {"original_date": original.isoformat(), "old_number": old_number}}


def _call_preview(ctx: Ctx, spec: dict, service_input: dict, number: int) -> dict:
    """The row's service preview. A refusal about the row becomes a row refusal with its line; a
    refusal about the call reaches the card unchanged."""
    try:
        return call_service(ctx, "move_in", spec["preview_service"], service_input)
    except Refusal as exc:
        if exc.code in _PASSTHROUGH:
            raise
        raise Refusal(_row_text(number, exc.message), "import_row", field="file") from None


def _preview_books(out: dict) -> list[BookLine]:
    """The preview's posting lines as the card shows them: the account, the party, the side."""
    try:
        raw = out["lines"]
    except (KeyError, TypeError) as exc:
        raise RuntimeError("a service preview answers its posting lines with account number and name, "
                           "debit, credit and party") from exc
    books = []
    for entry in raw:
        try:
            number = entry["account_number"]
            name = entry["account_name"]
            debit = Decimal(str(entry["debit"]))
            credit = Decimal(str(entry["credit"]))
        except (KeyError, TypeError, InvalidOperation) as exc:
            raise RuntimeError("a service preview answers its posting lines with account number and name, "
                               "debit, credit and party") from exc
        if (debit > 0) == (credit > 0):
            raise RuntimeError("a service preview answers each posting line as a debit or a credit")
        side, value = ("debit", debit) if debit > 0 else ("credit", credit)
        books.append(BookLine(str(number), str(name), entry.get("party") or None, side, value))
    if not books:
        raise RuntimeError("a service preview answers at least one posting line")
    return books


def _preview_read_entries(out: dict) -> list[tuple[str, str]]:
    """The preview's read set as table-and-key pairs."""
    entries = []
    for item in out.get("read_set") or []:
        try:
            table, key = item
        except (TypeError, ValueError) as exc:
            raise RuntimeError("a service preview answers its read set as table-and-key pairs") from exc
        entries.append((table, key))
    return entries


def _newcomer_books(spec: dict, control: dict, clearing: dict, party_name: str,
                    amount: Decimal) -> list[BookLine]:
    """The two books lines of a row whose party the card will add: the control account with the new
    party's name and the clearing account, at the open amount, as the service would post them."""
    owed = BookLine(control["number"], control["name"], party_name, "", amount)
    clear = BookLine(clearing["number"], clearing["name"], None, "", amount)
    if spec["local_kind"] == "bill":
        return [BookLine(clear.number, clear.name, None, "debit", amount),
                BookLine(owed.number, owed.name, party_name, "credit", amount)]
    return [BookLine(owed.number, owed.name, party_name, "debit", amount),
            BookLine(clear.number, clear.name, None, "credit", amount)]


@dataclass
class Resolved:
    """A row's party: the party when the row posts to it, nothing when the card adds the file's
    name, or the near party's name when the file's name only comes near it."""

    party: dict | None = None
    near: str | None = None


def _mapped(party_map: list[PartyMapEntry], party_name: str) -> str | None:
    """The party the map names for a file name, compared by the text's stored key."""
    key = text_key(party_name)
    for entry in party_map:
        if text_key(entry.file_name) == key:
            return entry.party
    return None


def _resolve_party(ctx: Ctx, spec: dict, party_name: str, number: int, create_missing: bool,
                   party_map: list[PartyMapEntry]) -> Resolved:
    """The row's party. The row posts to a party when the file's name is that party's name by its
    stored key. Otherwise the party map decides: a party's name, or "new". Without it, a name that
    only comes near one party's name is near, never posted; unknown adds it with the tick, else
    refuses with the row; ambiguous refuses with the row."""
    find = masters.find_customer if spec["party"] == "customer" else masters.find_supplier
    parties = masters.customers(ctx) if spec["party"] == "customer" else masters.suppliers(ctx)
    key = text_key(party_name)
    equal = [party for party in parties if text_key(party["name"]) == key]
    if len(equal) == 1:
        return Resolved(party=equal[0])
    mapped = _mapped(party_map, party_name)
    if mapped is None or equal:
        try:
            party = find(ctx, party_name)
        except Refusal as exc:
            if exc.code == f"{spec['party']}_unknown" and create_missing:
                return Resolved()
            if exc.code == f"{spec['party']}_ambiguous" and len(exc.options) == 1:  # one similar name: near
                return Resolved(near=exc.options[0])
            raise Refusal(_row_text(number, exc.message), "import_row", field="file") from None
        if text_key(party["name"]) == key:  # one of several equal names, the file's exactly
            return Resolved(party=party)
        return Resolved(near=party["name"])
    if text_key(mapped) == NEW_PARTY:
        return Resolved()
    try:
        return Resolved(party=find(ctx, mapped))
    except Refusal as exc:
        raise Refusal(_row_text(number, exc.message), "import_row", field="file") from None


def _plan_row(ctx: Ctx, inp: ImportOpenInvoices, spec: dict, vocabulary: Vocabulary,
              header: tuple[str, ...], mapping: dict[str, str], row, date_format: str | None,
              control: dict, clearing: dict, seen_old: set, newcomers: list[str]) -> PlannedRow:
    """One file row planned: its typed values, its party, its old-number check, and its service
    preview, or its built books lines when the card will add the party."""
    values = parse_row(vocabulary, header, mapping, row.number, row.cells,
                       ctx=ctx, date_format=date_format)
    party_name = values.get(spec["party"])
    if not party_name:
        raise Refusal(f"Row {row.number}: the {spec['party']} name is missing.", "import_row", field="file")
    old_number = values.get("old_number")
    if not old_number:
        raise Refusal(f"Row {row.number}: the old number is missing.", "import_row", field="file")
    amount = values.get("open_amount")
    if amount is None:
        raise Refusal(f"Row {row.number}: the open amount is missing.", "import_row", field="file")
    if amount == 0:
        raise Refusal(f"Row {row.number}: the open amount is zero; leave the row out.",
                      "import_row", field="file")
    original = values.get("original_date")
    if original is None:
        raise Refusal(f"Row {row.number}: the original date is missing.", "import_row", field="file")
    currency = values.get("currency")
    if currency and currency.upper() != ctx.currency:
        raise Refusal(f"Row {row.number}: {currency} is not the books' currency ({ctx.currency}); "
                      "enter this open item by hand.", "import_row", field="file")
    resolved = _resolve_party(ctx, spec, party_name, row.number, inp.create_missing, inp.party_map)
    party = resolved.party
    if resolved.near is not None:
        party_id = None
    elif party is None:
        if party_name not in newcomers:
            newcomers.append(party_name)
        party_id = None
    else:
        party_id = party["id"]
        if spec["party"] == "supplier" and (party.get("currency") or ctx.currency) != ctx.currency:
            raise Refusal(f"Row {row.number}: {party['currency']} is not the books' currency "
                          f"({ctx.currency}); enter this open item by hand.", "import_row", field="file")
    if spec["local_kind"] == "bill":
        dup_key: object = ((party_id or f"new:{party_name}"), old_number)
    else:
        dup_key = old_number
    if dup_key in seen_old:
        if spec["local_kind"] == "bill":
            raise Refusal(f"Row {row.number}: {old_number} appears twice for {party_name} in this file.",
                          "import_row", field="file")
        raise Refusal(f"Row {row.number}: {old_number} appears twice in this file.",
                      "import_row", field="file")
    seen_old.add(dup_key)
    due = values.get("due_date")
    note = values.get("note")
    books_name = None
    if resolved.near is not None:  # nothing posts until the owner says which party the name means
        books: list[BookLine] = []
        entries: list[tuple[str, str]] = []
    elif party_id is None:
        books = _newcomer_books(spec, control, clearing, party_name, amount)
        entries = []
    else:
        out = _call_preview(ctx, spec, _service_input(spec, party_id, amount, note, due, original,
                                                      old_number, ctx.currency), row.number)
        books = _preview_books(out)
        entries = _preview_read_entries(out)
        if party["name"] != party_name:
            books_name = party["name"]
    return PlannedRow(row.number, party_name, party_id, old_number, original, due, amount, note,
                      books, entries, books_name, resolved.near)


def _plan(ctx: Ctx, inp: ImportOpenInvoices, side: str) -> OpenItemsPlan:
    """Everything the card shows and the commit writes, in check order: the held file, the parse,
    the map, the dedup, the sign-off, the one-way check, the period, then each row."""
    spec = _SIDE[side]
    vocabulary = _VOCABULARY[side]
    start = books_start(ctx)
    held = held_file(ctx, inp.file)
    parsed = parse(held.data, held.name)
    # Sorted: the stored args sort every map, so the card shows the map sorted at propose and at
    # approval alike, and the two cards agree.
    mapping = dict(sorted(check_map(vocabulary, parsed.header, inp.column_map).items()))
    check_new_file(ctx, held)
    refuse_if_signed_off(ctx)
    if opening_position.opening_ways(ctx).get(spec["parties"]) == "hand":
        raise Refusal(f"The opening position already holds {spec['balances']}; import the rest by hand "
                      "or wipe the books first.", "open_items_by_opening")
    period = ledger.open_period(ctx, start)
    clearing = ledger.account_by_type(ctx, "opening_clearing")
    control = ledger.account_by_type(ctx, spec["control_role"])
    date_format, filled = resolve_date_format(ctx, vocabulary, parsed.header, mapping,
                                              parsed.rows, inp.date_format)
    planned_rows: list[PlannedRow] = []
    newcomers: list[str] = []
    seen_old: set = set()
    for row in parsed.rows:
        planned_rows.append(_plan_row(ctx, inp, spec, vocabulary, parsed.header, mapping, row,
                                      date_format, control, clearing, seen_old, newcomers))
    total = sum((planned.amount for planned in planned_rows), Decimal(0))
    near = [planned for planned in planned_rows if planned.near is not None]
    return OpenItemsPlan(side, held, parsed.header, parsed.rows, mapping, filled, period, start,
                         planned_rows, total, newcomers, clearing, near)


def _book_line(sh: Shown, currency: str, line: BookLine) -> None:
    """One posting line on the card: the account with its party, the side, the value."""
    name = line.name if line.party is None else f"{line.name} — {line.party}"
    sh.book(f"{line.number} {name}: {line.side} {sh.amount(line.value)} {currency}")


def _books(sh: Shown, ctx: Ctx, plan: OpenItemsPlan) -> None:
    """Each posting line of each of the first twenty rows, then one summed line for each account
    over the rows after them."""
    for planned in plan.rows[:CARD_ROWS]:
        for line in planned.books:
            _book_line(sh, ctx.currency, line)
    rest = plan.rows[CARD_ROWS:]
    if not rest:
        return
    summed: dict[tuple[str, str, str], Decimal] = {}
    for planned in rest:
        for line in planned.books:
            key = (line.number, line.name, line.side)
            summed[key] = summed.get(key, Decimal(0)) + line.value
    first, last = rest[0].number, rest[-1].number
    span = f"row {first}" if first == last else f"rows {first} to {last}"
    for (number, name, side), value in summed.items():
        sh.book(f"{number} {name}: {side} {sh.amount(value)} {ctx.currency} ({span})")


def _refuse_near(spec: dict, plan: OpenItemsPlan) -> None:
    """A file name that only comes near a party's name never posts and never shows a card: the first
    such row refuses, on the card and at the commit alike, with its two ways on as choices, the near
    party's name and the file's name as a new party."""
    if not plan.near:
        return
    planned = plan.near[0]
    text = (f"Row {planned.number}: {planned.party_name} is not a {spec['party']}'s name, but it is "
            f"near {planned.near}. Is it {planned.near}, or a new {spec['party']}?")
    new = f"add {planned.party_name} as new"
    raise Refusal(text, "party_near_match", options=[planned.near, new], field="party_map",
                  file_name=planned.party_name,
                  choices=[{"label": planned.near, "ref": planned.near}, {"label": new, "ref": NEW_PARTY}])


def _card(ctx: Ctx, inp: ImportOpenInvoices, plan: OpenItemsPlan) -> Shown:
    """The card of a planned file: the frame's lines, the rows with their amounts and dates, the
    total, where each document posts, the books lines, and the parties the card will add."""
    spec = _SIDE[plan.side]
    sh = Shown(ctx.currency)
    sh.title(spec["title"])
    head(sh, file=plan.held.name, kind=spec["kind"], source=inp.source,
         column_map=plan.mapping, header=list(plan.header), count=len(plan.rows))
    by_number = {planned.number: planned for planned in plan.rows}

    def _render(row) -> str:
        planned = by_number[row.number]
        name = planned.party_name
        if planned.books_name is not None:
            name = f"{name} as {planned.books_name}"
        text = f"{name}, {planned.old_number} of {_day(planned.original_date)}"
        if planned.due_date is not None:
            text += f", due {_day(planned.due_date)}"
        return f"{sh.amount(planned.amount)} {ctx.currency}: {text}"

    rows(sh, list(plan.parsed_rows), _render)
    sh.line("Total", f"{sh.amount(plan.total)} {ctx.currency}")
    sh.line("Posts", f"Each {spec['document']} posts on {_day(plan.start)}, when these books start, "
                     f"against {plan.clearing['number']} {plan.clearing['name']}, and keeps its own date, "
                     "due date and old number.")
    _books(sh, ctx, plan)
    for name in plan.newcomers:
        sh.warning(f"{name} is not a {spec['party']} yet; approving this card adds it as one.")
    if plan.filled is not None:
        sh.filled("date_format", plan.filled.value, plan.filled.why, plan.filled.text)
    return sh


def _preview(ctx: Ctx, inp: ImportOpenInvoices, side: str) -> Preview:
    """The card and its token, which binds the file's bytes: another file dropped under the same
    name makes the card stale. The approval amount is the file's total. A near name refuses here as
    it does at the commit, so no card shows or counts a row that cannot post."""
    plan = _plan(ctx, inp, side)
    _refuse_near(_SIDE[side], plan)
    sh = _card(ctx, inp, plan)
    card = sh.card()
    token = hashlib.sha256(
        f"{plan.held.sha256}|{json.dumps(card.as_dict(), sort_keys=True)}".encode()).hexdigest()
    preview = Preview(card, token)
    preview.needs = ApprovalNeeds(amount=plan.total)
    return preview


def preview_import_open_invoices(ctx: Ctx, inp: ImportOpenInvoices) -> Preview:
    return _preview(ctx, inp, INVOICES)


def preview_import_open_bills(ctx: Ctx, inp: ImportOpenBills) -> Preview:
    return _preview(ctx, inp, BILLS)


def _read_set(ctx: Ctx, inp: ImportOpenInvoices, side: str) -> list[tuple[str, str]]:
    """Each service preview's read set, the period, and, when the card will add a party, every
    party of the kind: anyone added before the approval makes the card stale."""
    plan = _plan(ctx, inp, side)
    seen = {("company", ctx.company_id), ("fiscal_period", plan.period["id"])}
    for planned in plan.rows:
        seen.update(planned.read_entries)
    if plan.newcomers or plan.near:
        parties = masters.customers(ctx) if side == INVOICES else masters.suppliers(ctx)
        seen.update(("party", row["id"]) for row in parties)
    return sorted(seen)


def read_set_import_open_invoices(ctx: Ctx, inp: ImportOpenInvoices) -> list[tuple[str, str]]:
    return _read_set(ctx, inp, INVOICES)


def read_set_import_open_bills(ctx: Ctx, inp: ImportOpenBills) -> list[tuple[str, str]]:
    return _read_set(ctx, inp, BILLS)


def _result_text(spec: dict, file: str, batch: int, count: int, total: str, numbers: list[str],
                 currency: str) -> str:
    """The posted sentence, the same at commit and on read-back: the count, the file, the batch,
    the numbers, the total."""
    if count == 1:
        return (f"Imported 1 {spec['one']} from {file} as batch {batch}: {numbers[0]}, "
                f"{total} {currency}.")
    return (f"Imported {count} {spec['many']} from {file} as batch {batch}: {numbers[0]} to "
            f"{numbers[-1]}, {total} {currency}.")


def _call_make(ctx: Ctx, spec: dict, service_input: dict, number: int) -> dict:
    """One row's document, in file order. A refusal about the row names its line."""
    try:
        return call_service(ctx, "move_in", spec["make_service"], service_input)
    except Refusal as exc:
        if exc.code in _PASSTHROUGH:
            raise
        raise Refusal(_row_text(number, exc.message), "import_row", field="file") from None


def _commit(ctx: Ctx, inp: ImportOpenInvoices, key: str, side: str) -> Result:
    """Under the chain lock: plan again, add each missing party, make each row's document in file
    order, and record the batch with each row's old number, the document's id and number."""
    spec = _SIDE[side]
    ledger.lock_chain(ctx)
    plan = _plan(ctx, inp, side)
    _refuse_near(spec, plan)
    made: dict[str, str] = {}
    for name in plan.newcomers:
        made[name] = add_party(ctx, spec["party"], name, file=plan.held.name)
    numbers: list[str] = []
    batch_rows: list[dict] = []
    for planned in plan.rows:
        party_id = planned.party_id if planned.party_id is not None else made[planned.party_name]
        out = _call_make(ctx, spec, _service_input(spec, party_id, planned.amount, planned.note,
                                                   planned.due_date, planned.original_date,
                                                   planned.old_number, ctx.currency),
                         planned.number)
        number = out.get("number")
        if not number:
            raise RuntimeError("a make service answers the document's number")
        doc_id = out.get(spec["document_id_field"]) or out.get("id")
        if not doc_id:
            raise RuntimeError("a make service answers the document's id")
        numbers.append(number)
        batch_rows.append({"row_no": planned.number, "old_ref": planned.old_number,
                           "local_kind": spec["local_kind"], "local_id": doc_id, "label": number})
    batch = record(ctx, spec["kind"], plan.held, inp.source, plan.mapping, batch_rows,
                   total=plan.total, operation_key=key)
    total_text = canonical(plan.total, ctx.currency)
    return Result(_result_text(spec, plan.held.name, batch, len(plan.rows), total_text, numbers,
                               ctx.currency),
                  {"batch": batch, "count": len(plan.rows), "total": total_text, "numbers": numbers})


def commit_import_open_invoices(ctx: Ctx, inp: ImportOpenInvoices, key: str) -> Result:
    return _commit(ctx, inp, key, INVOICES)


def commit_import_open_bills(ctx: Ctx, inp: ImportOpenBills, key: str) -> Result:
    return _commit(ctx, inp, key, BILLS)


def _by_key(ctx: Ctx, key: str) -> Result | None:
    """A committed card by its operation key, from its outcome row."""
    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    saved = json.loads(row["result_json"])
    return Result(saved.get("text") or "", saved.get("data") or {})


def open_invoices_by_key(ctx: Ctx, key: str) -> Result | None:
    return _by_key(ctx, key)


def open_bills_by_key(ctx: Ctx, key: str) -> Result | None:
    return _by_key(ctx, key)


IMPORT_OPEN_INVOICES_CONTRACT = WriteContract(
    "import_movein_open_invoices", "move_in", "write",
    "Bring open invoices from a held CSV file: one row per invoice, each posted on the books' start "
    "date against the Temporary Opening account, keeping its original date, due date and old number. "
    "Name the held file and the column map; approve one card per file.",
    ImportOpenInvoices, preview=preview_import_open_invoices, commit=commit_import_open_invoices,
    find_by_operation_key=open_invoices_by_key, read_set=read_set_import_open_invoices,
    moves_money=True, policy_class="ask", no_date_reason=dict(NO_DATE_REASON), amounts=("total",))

IMPORT_OPEN_BILLS_CONTRACT = WriteContract(
    "import_movein_open_bills", "move_in", "write",
    "Bring open bills from a held CSV file: one row per bill, each posted on the books' start date "
    "against the Temporary Opening account, keeping its original date, due date and old number. Name "
    "the held file and the column map; approve one card per file.",
    ImportOpenBills, preview=preview_import_open_bills, commit=commit_import_open_bills,
    find_by_operation_key=open_bills_by_key, read_set=read_set_import_open_bills,
    moves_money=True, policy_class="ask", no_date_reason=dict(NO_DATE_REASON), amounts=("total",))


CONTRACTS = [IMPORT_OPEN_INVOICES_CONTRACT, IMPORT_OPEN_BILLS_CONTRACT]

DECLARES = {
    "tool_areas": {"import_movein_open_invoices": ToolPlace(area="move_in", place=50),
                   "import_movein_open_bills": ToolPlace(area="move_in", place=60)},
    "uses": ["sales.preview_make_invoice?", "sales.make_invoice?",
             "purchases.preview_make_bill?", "purchases.make_bill?"],
    "approval_amounts": ["import_movein_open_invoices", "import_movein_open_bills"],
}
