"""Opening stock from a held CSV file, against Temporary Opening.

The person drops the file in the chat; it waits in the hold, and this card
reads it by name. The model names only the file and the column map. Each
row holds an item, a warehouse, a quantity and a rate. The rows post
through the stock service for another plugin, on the books' start, against
the account of role `opening_clearing`. The balances file's stock row is
checked against what comes in here.

One way only: when opening stock already came by hand, the file way is
refused, and after a stock file the hand ways refuse.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import masters, models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Amount, ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.ledger import lock_chain
from erpclaw_core.money import fmt_qty
from erpclaw_core.plugins import call_service

from . import card as card_frame
from .batches import check_new_file, record, refuse_if_signed_off
from .column_map import DECIMAL, TEXT, FieldSpec, Vocabulary, check_map, typed_rows
from .csv_file import parse_csv
from .held import held_file

NAME = "import_movein_stock"
CALLER = "move_in"
PREVIEW_SERVICE = "stock.preview_opening_stock"
MAKE_SERVICE = "stock.make_opening_stock"

VOCABULARY = Vocabulary("stock", {
    "item": FieldSpec(True, TEXT, length=200, label="the item name"),
    "warehouse": FieldSpec(True, TEXT, length=140, label="the warehouse name"),
    "quantity": FieldSpec(True, DECIMAL, negative="; opening stock takes quantities and rates above zero."),
    "rate": FieldSpec(True, DECIMAL, negative="; opening stock takes quantities and rates above zero."),
})


class ImportMoveinStock(Input):
    file: str = card_frame.file_field()
    source: Literal["spreadsheet"] = Field(
        default=card_frame.SOURCE_DEFAULT, description=card_frame.SOURCE_DESCRIPTION)
    column_map: dict[str, str] = card_frame.column_map_field()

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Opening stock posts on the books' start, so it takes no date."""
        return True


def _checked_row(number: int, typed: dict) -> dict:
    """A typed row with every cell present and above zero where it counts."""
    item, warehouse = typed["item"], typed["warehouse"]
    if not item:
        raise Refusal(f"Row {number}: the item name is empty; name the item.", "import_row", field="file")
    if not warehouse:
        raise Refusal(f"Row {number}: the warehouse name is empty; name the warehouse.", "import_row",
                      field="file")
    quantity, rate = typed["quantity"], typed["rate"]
    if quantity is None:
        raise Refusal(f"Row {number}: the quantity is empty; give a quantity above zero.", "import_row",
                      field="file")
    if quantity <= 0:
        raise Refusal(f"Row {number}: the quantity is zero; give a quantity above zero.", "import_row",
                      field="file")
    if rate is None:
        raise Refusal(f"Row {number}: the rate is empty; give a rate above zero.", "import_row", field="file")
    if rate <= 0:
        raise Refusal(f"Row {number}: the rate is zero; give a rate above zero.", "import_row", field="file")
    return {"item": item, "warehouse": warehouse, "quantity": quantity, "rate": rate}


def _service_lines(values: list[dict]) -> list[dict]:
    """The rows as the stock service takes them: names and plain decimal text."""
    return [{"item": value["item"], "warehouse": value["warehouse"], "quantity": str(value["quantity"]),
             "rate": str(value["rate"])} for value in values]


def _row_refusal(exc: Refusal, rows) -> Refusal:
    """A service refusal with its file row; one without a line passes unchanged.

    The service counts the lines it was sent from 1; the map back to the
    file's own line numbers keeps skipped blank lines out of the count.
    """
    line = exc.data.get("line")
    if not isinstance(line, int) or isinstance(line, bool) or line < 1 or line > len(rows):
        return exc
    return Refusal(f"Row {rows[line - 1].number}: {exc.message}", "import_row", exc.options, field="file")


def plan(ctx: Ctx, inp: ImportMoveinStock) -> dict:
    """The held file, the parse, the map, the dedup, the sign-off, the cells,
    then the stock service's preview with every row as a line."""
    held = held_file(ctx, inp.file)
    parsed = parse_csv(held)
    mapping = dict(sorted(check_map(VOCABULARY, parsed.header, inp.column_map).items()))
    # The approval reloads the card's fields with sorted keys; the map renders
    # in its own order, so the plan keeps one order from the start.
    check_new_file(ctx, held)
    refuse_if_signed_off(ctx)
    typed = typed_rows(ctx, parsed, VOCABULARY, mapping)
    values = [_checked_row(row.number, row.values) for row in typed.rows]
    try:
        out = call_service(ctx, CALLER, PREVIEW_SERVICE, {"lines": _service_lines(values)})
    except Refusal as exc:
        raise _row_refusal(exc, parsed.rows) from None
    return {"held": held, "parsed": parsed, "typed": typed, "map": mapping, "values": values, "preview": out}


def _books_start(ctx: Ctx) -> date:
    """The first fiscal year starts the books, and the stock posts on it."""
    year = ctx.conn.execute(select(m.fiscal_year).where(
        m.fiscal_year.c.company_id == ctx.company_id
    ).order_by(m.fiscal_year.c.start_date, m.fiscal_year.c.id).limit(1)).mappings().first()
    if year is None:
        raise Refusal("These books have no first fiscal year; set up the books before opening stock.",
                      "no_fiscal_year")
    return year["start_date"]


def _clearing(lines: list[dict]) -> tuple[str, str]:
    """The counter account the stock posts against: the posting's credit line."""
    for entry in lines:
        if Decimal(entry["credit"]):
            return entry["account_number"], entry["account_name"]
    return lines[0]["account_number"], lines[0]["account_name"]


def preview_stock(ctx: Ctx, inp: ImportMoveinStock) -> Preview:
    planned = plan(ctx, inp)
    out = planned["preview"]
    held = planned["held"]
    parsed = planned["parsed"]
    total = Decimal(out["total"])
    sh = Shown(ctx.currency)
    sh.title("Import opening stock")
    card_frame.head(sh, file=held.name, kind="stock", source=inp.source,
                    column_map=planned["map"], header=list(parsed.header),
                    count=len(parsed.rows))
    sh.line("Total", f"{sh.amount(total)} {ctx.currency}")
    shown = {row.number: detail for row, detail in zip(parsed.rows, out["details"])}

    def _render(row) -> str:
        detail = shown[row.number]
        unit = masters.find_item(ctx, detail["item"])["unit"]
        return (f"{detail['item']}: {fmt_qty(Decimal(detail['quantity']))} {unit} in {detail['warehouse']} at "
                f"{sh.unit_price(Decimal(detail['rate']))} {ctx.currency}: "
                f"{sh.amount(Decimal(detail['value']))} {ctx.currency}")

    card_frame.rows(sh, list(parsed.rows), _render)
    start = _books_start(ctx)
    number, name = _clearing(out["lines"])
    sh.line("Posting", f"The stock posts on {start.day} {start:%b %Y} against {number} {name}; "
                       "the balances file's stock row is checked against it.")
    for entry in out["lines"]:
        debit, credit = Decimal(entry["debit"]), Decimal(entry["credit"])
        side, value = ("debit", debit) if debit else ("credit", credit)
        sh.book(f"{entry['account_number']} {entry['account_name']}: "
                f"{side} {sh.amount(value)} {ctx.currency}")
    card = sh.card()
    token = hashlib.sha256(json.dumps(
        {"card": card.as_dict(), "sha": held.sha256, "rows": out["read_set"]},
        sort_keys=True).encode()).hexdigest()
    preview = Preview(card, token)
    preview.needs = ApprovalNeeds(amount=total)
    return preview


def stock_read_set(ctx: Ctx, inp: ImportMoveinStock) -> list[tuple[str, str]]:
    """The service preview's read set: the card turns stale when it moves."""
    return [tuple(row) for row in plan(ctx, inp)["preview"]["read_set"]]


def commit_stock(ctx: Ctx, inp: ImportMoveinStock, key: str) -> Result:
    lock_chain(ctx)
    planned = plan(ctx, inp)
    parsed = planned["parsed"]
    held = planned["held"]
    try:
        out = call_service(ctx, CALLER, MAKE_SERVICE, {"lines": _service_lines(planned["values"])})
    except Refusal as exc:
        raise _row_refusal(exc, parsed.rows) from None
    rows = [{"row_no": row.number, "local_kind": "stock",
             "label": f"{detail['item']} in {detail['warehouse']}"}
            for row, detail in zip(parsed.rows, out["details"])]
    number = record(ctx, "stock", held, inp.source, planned["map"], rows,
                    total=Decimal(out["total"]))
    total = out["total"]
    return Result(f"Imported opening stock from {held.name} as batch {number}: "
                  f"{out['number']}, {total} {ctx.currency}.",
                  {"batch": number, "count": len(rows), "total": total, "number": out["number"]}, [total],
                  [Amount("value", out["number"], total, ctx.currency)])


def find_stock(ctx: Ctx, key: str) -> Result | None:
    """A committed import by its operation key, from its outcome row."""
    o, a = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(o.c.result_json).join(a, a.c.id == o.c.approval_id).where(
        o.c.company_id == ctx.company_id, o.c.key == key, o.c.status == "committed", a.c.contract == NAME
    )).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**entry) for entry in result.get("amounts", [])])


CONTRACT = WriteContract(
    NAME, "move_in", "write",
    "Import opening stock from a held CSV file: each row's item, warehouse, quantity and rate posts on the "
    "books' start against Temporary Opening. Call movein_file_header first and map its columns.",
    ImportMoveinStock, preview=preview_stock, commit=commit_stock, find_by_operation_key=find_stock,
    read_set=stock_read_set, planned=None, amounts=("value",), moves_money=True, policy_class="ask",
    no_date_reason={"en": "Opening stock posts on the books' start."})

CONTRACTS = [CONTRACT]

DECLARES = {"tool_areas": {NAME: ToolPlace(area="move_in", place=70)},
            "uses": [PREVIEW_SERVICE + "?", MAKE_SERVICE + "?"],
            "approval_amounts": [NAME]}
