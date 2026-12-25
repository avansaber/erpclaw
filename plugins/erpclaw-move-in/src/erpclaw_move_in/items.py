"""Items from a spreadsheet file: one card per file, approved before anything is stored.

The person drops a CSV file into the chat; it waits in the hold, and code reads
it by its name. The model names only the column map, as a tool field; the card
shows the map and the first rows; code checks the types and each row against
the same rules as adding an item by hand. One bad row refuses the whole card
and stores nothing. Approving the card adds the items, links their old ids,
and records the file as one batch.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Literal

from pydantic import Field, ValidationError
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit
from erpclaw_core.contracts import Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.item_contracts import AddItem, committed, item_kind_unit, item_plan, item_stock_plan
from erpclaw_core.masters import create_item, near, same_name
from erpclaw_core.plugins import call_service

from . import card
from .batches import check_new_file, record
from .column_map import CHOICE, DECIMAL, TEXT, FieldSpec, Vocabulary, check_map, check_old_id_and_link, typed_rows
from .csv_file import parse_csv
from .held import HeldFile, held_file

VOCABULARY = Vocabulary(kind="items", fields={
    "item": FieldSpec(required=True, type=TEXT, length=200, label="the item name"),
    "price": FieldSpec(required=True, type=DECIMAL, negative=". A price is above zero."),
    "unit": FieldSpec(required=False, type=TEXT, length=20, label="the unit"),
    "kind": FieldSpec(required=False, type=CHOICE, words=("service", "stock")),
    "valuation": FieldSpec(required=False, type=CHOICE, words=("fifo", "moving_average")),
    "warehouse": FieldSpec(required=False, type=TEXT, length=200, label="the warehouse name"),
    "code": FieldSpec(required=False, type=TEXT, length=40, label="the item code"),
    "old_id": FieldSpec(required=False, type=TEXT, length=200, label="the old id"),
})

# For the typed step price is optional: an empty cell becomes nothing, and the
# hand card's question names the row, not an empty-cell refusal.
TYPED_VOCABULARY = Vocabulary(kind="items", fields={
    **VOCABULARY.fields, "price": replace(VOCABULARY.fields["price"], required=False)})

USES = ["stock.list_warehouses?", "stock.preview_create_warehouse?", "stock.create_warehouse?",
        "stock.preview_make_stock_item?", "stock.make_stock_item?"]


class ImportMoveinItems(Input):
    file: str = card.file_field()
    source: Literal["spreadsheet"] = Field(default=card.SOURCE_DEFAULT, description=card.SOURCE_DESCRIPTION)
    column_map: dict[str, str] = card.column_map_field()
    warehouse: str | None = Field(
        default=None, max_length=200,
        description="The warehouse for stock rows that name none, only if the owner said which. "
                    "Left out, the books ask when there is more than one place; with none, Main Warehouse is made.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Importing items posts nothing, so it takes no date."""
        return True


def _row_books_check(ctx: Ctx, built: AddItem, row_no: int):
    """Each row through the shared item check with this card as the caller: an
    exact duplicate refuses, a near name comes back for the card's warning,
    stock fields on a service row and a taken code refuse, and a missing price
    asks the hand card's question. Each refusal names its row."""
    try:
        return item_plan(ctx, built, caller="move_in")
    except Refusal as refused:
        if refused.code in ("item_price_missing", "code_exists"):
            raise Refusal(f"Row {row_no}: {refused.message}", refused.code) from None
        raise Refusal(f"Row {row_no}: {refused.message}", "import_row") from None


def _place_choices(refused: Refusal) -> dict:
    """The warehouse field and the choices of the shared check's question, when it gave any."""
    choices = refused.data.get("choices")
    return {"field": "warehouse", "choices": choices} if choices else {}


def _row_stock_refusal(row_no: int, warehouse: str | None, refused: Refusal) -> Refusal:
    """The shared stock check's refusal as this file's row refusal, in the file's words. A question about the
    place keeps its choices, as the item card gives them."""
    if refused.code == "plugin_not_enabled":
        return Refusal(f"Row {row_no}: keeping stock is not switched on in these books.", "import_row")
    if refused.code == "valuation_method_missing":
        return Refusal(f"Row {row_no}: a stock item needs fifo or moving_average.", "import_row")
    if refused.code == "warehouse_unknown":
        return Refusal(f"Row {row_no}: there is no warehouse called {warehouse}; add it first.", "import_row",
                       options=list(refused.options), **_place_choices(refused))
    if refused.code == "warehouse_ambiguous":
        names = list(refused.options) or [c.get("label", "") for c in refused.data.get("choices", [])]
        return Refusal(f"Row {row_no}: which warehouse? {', '.join(names)}.", "import_row",
                       options=list(refused.options), **_place_choices(refused))
    return Refusal(f"Row {row_no}: {refused.message}", "import_row")


def _row_stock(ctx: Ctx, plan: _Plan, built: AddItem, row_no: int, warehouse: str | None):
    """One stock row through the shared stock check with this card as the
    caller. The first row that needs a new warehouse keeps its preview; later
    rows reuse it, so the file makes one warehouse."""
    try:
        stock = item_stock_plan(ctx, built, caller="move_in")
    except Refusal as refused:
        raise _row_stock_refusal(row_no, warehouse, refused) from None
    plan.stock_read_set.extend(tuple(row) for row in stock["read_set"])
    if stock["warehouse"] is not None:
        found = stock["warehouse"]
        return stock["method"], found["warehouse"], found["name"], False
    if plan.created is None:
        plan.created = stock["create"]
    return stock["method"], None, plan.created["name"], True


@dataclass
class _Row:
    number: int
    name: str
    price: Decimal
    unit: str
    kind: str
    method: str | None
    warehouse_id: str | None
    warehouse_name: str | None
    warehouse_new: bool
    code: str | None
    old_id: str | None


@dataclass
class _Plan:
    held: HeldFile
    source: str
    column_map: dict[str, str]
    header: tuple[str, ...]
    rows: list[_Row] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    created: dict | None = None  # the warehouse this file makes, previewed once
    stock_read_set: list[tuple[str, str]] = field(default_factory=list)
    item_ids: list[str] = field(default_factory=list)  # every item, for the read set


def _plan(ctx: Ctx, inp: ImportMoveinItems) -> _Plan:
    held = held_file(ctx, inp.file)
    parsed = parse_csv(held)
    check_map(VOCABULARY, parsed.header, inp.column_map)
    check_new_file(ctx, held)
    # Masters mix freely with the move at any time: unlike a file that posts,
    # this card never refuses on the sign-off, and it looks up no earlier batch.
    # (No refuse_if_signed_off, no find_batch.)
    ordered = dict(sorted(inp.column_map.items(), key=lambda pair: list(parsed.header).index(pair[0])))
    typed = typed_rows(ctx, parsed, TYPED_VOCABULARY, ordered)
    items = [dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id)).mappings()]
    plan = _Plan(held=held, source=inp.source, column_map=ordered, header=parsed.header,
                 item_ids=[r["id"] for r in items])
    earlier: list[str] = []
    seen_old: dict[str, str] = {}
    seen_codes: dict[str, str] = {}
    for typed_row in typed.rows:
        values = typed_row.values
        row_no = typed_row.number
        try:
            built = AddItem(name=values["item"], unit=values.get("unit"), price=values["price"],
                            kind=values.get("kind"), valuation_method=values.get("valuation"),
                            warehouse=values.get("warehouse"), code=values.get("code"))
        except ValidationError as error:
            first = error.errors()[0]
            place = first["loc"][0] if first["loc"] else ""
            raise Refusal(f"Row {row_no}: {place}: {first['msg']}" if place else f"Row {row_no}: {first['msg']}",
                          "import_row") from None
        kind, unit = item_kind_unit(built)
        if kind == "stock" and built.warehouse is None and inp.warehouse is not None:
            built = built.model_copy(update={"warehouse": inp.warehouse})  # the one the person named for the file
        near_books = _row_books_check(ctx, built, row_no)
        twice = next((old for old in earlier if same_name(built.name, old, True)), None)
        if twice is not None:
            raise Refusal(f"Row {row_no}: {built.name} appears twice in this file.", "import_row")
        near_file = None
        if earlier:
            near_file = (near([{"name": old} for old in earlier], built.name, plural=True) or [None])[0]
        similar = near_books if near_books is not None else near_file
        if similar is not None:
            plan.warnings.append(f"Row {row_no}: {similar['name']} is already an item; "
                                 f"this adds {built.name} as another one.")
        method, warehouse_id, warehouse_name, warehouse_new = None, None, None, False
        if kind == "stock":
            method, warehouse_id, warehouse_name, warehouse_new = _row_stock(
                ctx, plan, built, row_no, built.warehouse)
        code = values.get("code")
        if code is not None and code.casefold() in seen_codes:
            raise Refusal(f"Row {row_no}: {code} appears twice in this file.", "import_row")
        old_id = values.get("old_id")
        if old_id is not None:
            check_old_id_and_link(ctx, row_no=row_no, kind="item", source=inp.source,
                                  old_id=old_id, label=built.name, seen=seen_old)
        earlier.append(built.name)
        if code is not None:
            seen_codes[code.casefold()] = built.name
        plan.rows.append(_Row(row_no, built.name, built.price, unit, kind, method, warehouse_id,
                              warehouse_name, warehouse_new, code, old_id))
    return plan


def _row_text(sh: Shown, currency: str, row: _Row) -> str:
    price = sh.unit_price(row.price)
    if row.kind == "stock":
        method = "FIFO" if row.method == "fifo" else "Moving average"
        text = f"{row.name}, {price} {currency} per {row.unit}, stock ({method}) in {row.warehouse_name}"
    else:
        text = f"{row.name}, {price} {currency} per {row.unit}, service"
    if row.code is not None:
        text += f", code {row.code}"
    if row.old_id is not None:
        text += f", old id {row.old_id}"
    return text


def preview_import_movein_items(ctx: Ctx, inp: ImportMoveinItems) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    card.head(sh, file=plan.held.name, kind="items", source=plan.source,
              column_map=plan.column_map, header=plan.header, count=len(plan.rows))
    card.rows(sh, plan.rows, lambda row: _row_text(sh, ctx.currency, row))
    if plan.created is not None:
        sh.line("Warehouse", f"Create {plan.created['name']} as the company's default warehouse")
    for warning in plan.warnings:
        sh.warning(warning)
    if any(row.kind == "stock" for row in plan.rows):
        sh.book("Nothing is posted. Stock: none yet; import opening stock or receive it.")
    else:
        card.nothing_posted(sh)
    sh.title("Import items from a file")
    token = state_token(plan.held.sha256, plan.source, json.dumps(plan.column_map, sort_keys=True),
                        json.dumps([[r.number, r.name, str(r.price), r.unit, r.kind, r.method,
                                     r.warehouse_id, r.warehouse_name, r.warehouse_new, r.code,
                                     r.old_id] for r in plan.rows]),
                        json.dumps(plan.warnings), json.dumps(plan.created, sort_keys=True))
    return Preview(sh.card(), token)


def read_set_import_movein_items(ctx: Ctx, inp: ImportMoveinItems) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return sorted({("company", ctx.company_id)}
                  | {("item", item_id) for item_id in plan.item_ids}
                  | set(plan.stock_read_set))


def commit_import_movein_items(ctx: Ctx, inp: ImportMoveinItems, key: str) -> Result:
    ledger.lock_chain(ctx)
    plan = _plan(ctx, inp)
    made: str | None = None
    if plan.created is not None:
        made = call_service(ctx, "move_in", "stock.create_warehouse",
                            {"name": plan.created["name"], "account": plan.created["account"]["account"],
                             "company_default": plan.created["company_default"]})["warehouse"]
    batch_rows = []
    for row in plan.rows:
        item_id = create_item(ctx, row.name, row.price, row.unit, code=row.code)
        if row.kind == "stock":
            call_service(ctx, "move_in", "stock.make_stock_item",
                         {"item": item_id, "method": row.method,
                          "default_warehouse": made if row.warehouse_new else row.warehouse_id})
        detail = {"name": row.name, "unit": row.unit, "price": str(row.price), "kind": row.kind}
        if row.code is not None:
            detail["code"] = row.code
        audit(ctx, "add_item", "item", item_id, detail=detail)
        if row.old_id is not None:
            check_old_id_and_link(ctx, row_no=row.number, kind="item", source=plan.source,
                                  old_id=row.old_id, label=row.name, local_id=item_id)
        batch_rows.append({"row_no": row.number, "old_ref": row.old_id, "local_kind": "item",
                           "local_id": item_id, "label": row.name})
    number = record(ctx, "items", plan.held, plan.source, plan.column_map, batch_rows, operation_key=key)
    count = len(plan.rows)
    return Result(f"Imported {count} item{'s' if count != 1 else ''} from {plan.held.name} as batch {number}.",
                  {"batch": number, "count": count})


IMPORT_MOVEIN_ITEMS = WriteContract(
    "import_movein_items", "move_in", "write",
    "Import items from a held spreadsheet file, one card per file. The model names only the column map; code reads "
    "the file by its name, checks each row as adding an item by hand would, and approving adds the items.",
    ImportMoveinItems, preview=preview_import_movein_items, commit=commit_import_movein_items,
    find_by_operation_key=committed, read_set=read_set_import_movein_items,
    moves_money=False, policy_class="ask", amounts=("rate",),
    no_date_reason={"en": "Importing items posts nothing."})

CONTRACTS = [IMPORT_MOVEIN_ITEMS]
SERVICES = []
DECLARES = {"tool_areas": {"import_movein_items": ToolPlace(area="move_in", place=40)}, "uses": list(USES)}
