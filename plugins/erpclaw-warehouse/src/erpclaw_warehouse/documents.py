"""The pick list and the packing slip as numbered documents on the hub.

This plugin declares both documents and builds their models from its own rows; the hub renders each one as text,
HTML and PDF, and its page route serves the PDF by number at the hub's `pdf_url`. Item names come from the core's
item rows, bin codes and lot numbers through stock's declared services, as the pick list and packing slip reads give
them: a lot that stock no longer holds in the warehouse is named so. Neither document holds money, and nothing here
writes.

- The pick list (the issue note) is served by the pick list's number: the order it picks for, the warehouse, the
  status and the picker, with one row for each line: item, bin (or the unassigned stock), lot, serial, the quantity
  to pick, the quantity picked and the unit.
- The packing slip is served by a package number: the hub keeps one document for each series, and the pick list
  holds the pick list series. Any package of a pick list opens the slip of that list, headed by that package, with
  every package of the list and what each holds: kind, state, barcode, item, lot, quantity and unit. It is the
  dispatch check, so each package's barcode is on it.

A cancelled pick list keeps both documents, marked as cancelled.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.dates import day_of_timestamp
from erpclaw_core.declarations import DocumentDecl
from erpclaw_core.documents import DocumentModel, Table, TableColumn
from erpclaw_core.money import fmt_qty

from . import tables as t
from .bins import UNASSIGNED, _stock
from .confirm import _pick_lines
from .packing import _lot_numbers, _packages, _packed
from .picks import ZERO, _find_pick, _items, _warehouse_name

GONE = "no longer on hand"  # the lot cell of a lot that stock no longer holds in the warehouse
PICKER_LINE = "Picker: ____________________"  # no picker on record: the printed document leaves the line to sign

PICK_COLUMNS = [TableColumn(key="item", title="Item", width=4), TableColumn(key="bin", title="Bin", width=2),
                TableColumn(key="lot", title="Lot", width=2), TableColumn(key="serial", title="Serial", width=2),
                TableColumn(key="to_pick", title="To pick", width=2, align="right"),
                TableColumn(key="picked", title="Picked", width=2, align="right"),
                TableColumn(key="unit", title="Unit", width=2)]
SLIP_COLUMNS = [TableColumn(key="package", title="Package", width=4), TableColumn(key="kind", title="Kind", width=3),
                TableColumn(key="state", title="State", width=2), TableColumn(key="barcode", title="Barcode", width=3),
                TableColumn(key="item", title="Item", width=4), TableColumn(key="lot", title="Lot", width=2),
                TableColumn(key="quantity", title="Quantity", width=3, align="right"),
                TableColumn(key="unit", title="Unit", width=2)]


class DocumentNumber(ServiceModel):
    number: str


def _unknown(said: str) -> Refusal:
    return Refusal(f"I can't find document '{said.strip()}'.", "document_unknown")


def _day(ctx: Ctx, stamp: datetime) -> date:
    """The company's calendar day of a row's time stamp."""
    return day_of_timestamp(ctx, stamp.timestamp())


def _cells(**cells: str | None) -> dict[str, str]:
    """A table row of the cells that hold text: an empty cell is left out, so the text form does not name it."""
    return {key: value for key, value in cells.items() if value}


def _warehouse_line(ctx: Ctx, pick: dict) -> str:
    return f"Warehouse: {_warehouse_name(ctx, pick['warehouse_id'])}."


def _picker_line(pick: dict) -> str:
    return f"Picker: {pick['picker']}." if pick["picker"] else PICKER_LINE


def _document(ctx: Ctx, kind: str, title: str, file_word: str, number: str, day: date, pick: dict,
              references: list[str], table: Table) -> dict:
    return DocumentModel(kind=kind, template=f"warehouse-{file_word.lower()}/1", title=title, number=number,
                         date=day, currency=ctx.currency, file_word=file_word,
                         mark="Cancelled" if pick["status"] == "cancelled" else None, references=references,
                         table=table, closing=False).model_dump(mode="json")


def pick_list_model(ctx: Ctx, inp: DocumentNumber) -> dict:
    """The hub model of one pick list by its number; any other number refuses `document_unknown`."""
    try:
        pick = _find_pick(ctx, inp.number)
    except Refusal as refusal:
        if refusal.code != "pick_unknown":
            raise
        raise _unknown(inp.number) from None
    lines = _pick_lines(ctx, pick)
    items = _items(ctx, {r["item_id"] for r in lines})
    codes: dict[str, str] = {}
    for iid in sorted({r["item_id"] for r in lines if r["bin_id"]}):
        found = _stock(ctx, "bin_quantities", item=iid, warehouse=pick["warehouse_id"])["bins"]
        codes.update({b["bin"]: b["code"] for b in found})
    lots = _lot_numbers(ctx, pick, items)
    rows = [_cells(item=items[r["item_id"]]["name"], bin=codes[r["bin_id"]] if r["bin_id"] else UNASSIGNED,
                   lot=lots.get(r["lot_id"], GONE) if r["lot_id"] else None, serial=r["serial"],
                   to_pick=r["to_pick"], picked=r["picked"], unit=items[r["item_id"]]["unit"]) for r in lines]
    day = _day(ctx, pick["created_at"])
    references = [f"{pick['number']}, dated {day:%d %b %Y}, for order {pick['order_number']}.",
                  _warehouse_line(ctx, pick), f"Status: {pick['status']}.", _picker_line(pick)]
    return _document(ctx, "pick_list", "Pick list", "Pick-List", pick["number"], day, pick, references,
                     Table(columns=PICK_COLUMNS, rows=rows))


def packing_slip_model(ctx: Ctx, inp: DocumentNumber) -> dict:
    """The hub model of the packing slip a package number opens: every package of that package's pick list, each
    with what it holds by item and lot in pick line order. Any other number refuses `document_unknown`."""
    package = ctx.conn.execute(select(t.package).where(
        t.package.c.company_id == ctx.company_id, t.package.c.number == inp.number.strip().upper())).mappings().first()
    if package is None:
        raise _unknown(inp.number)
    pick = dict(ctx.conn.execute(select(t.pick).where(
        t.pick.c.company_id == ctx.company_id, t.pick.c.id == package["pick_id"])).mappings().one())
    packages = _packages(ctx, pick)
    packed = _packed(ctx, pick)
    items = _items(ctx, {p["item_id"] for p in packed})
    lots = _lot_numbers(ctx, pick, items)
    held: dict[str, dict[tuple, Decimal]] = {box["id"]: {} for box in packages}
    for p in packed:
        contents = held[p["package_id"]]
        contents[(p["item_id"], p["lot_id"])] = contents.get((p["item_id"], p["lot_id"]), ZERO) + p["qty"]
    rows = []
    for box in packages:
        head = {"package": box["number"], "kind": box["kind"], "state": box["status"], "barcode": box["barcode"]}
        rows += [_cells(**head, item=items[iid]["name"], lot=lots.get(lot, GONE) if lot else None,
                        quantity=fmt_qty(qty), unit=items[iid]["unit"])
                 for (iid, lot), qty in held[box["id"]].items()] or [_cells(**head)]
    place = next(n for n, box in enumerate(packages, start=1) if box["id"] == package["id"])
    day = _day(ctx, package["created_at"])
    references = [f"{package['number']}, dated {day:%d %b %Y}: package {place} of {len(packages)} of pick list "
                  f"{pick['number']}, for order {pick['order_number']}.",
                  _warehouse_line(ctx, pick), _picker_line(pick)]
    return _document(ctx, "packing_slip", "Packing slip", "Packing-Slip", package["number"], day, pick, references,
                     Table(columns=SLIP_COLUMNS, rows=rows))


SERVICES = [
    Service("pick_list_model", "read", DocumentNumber, DocumentModel, pick_list_model),
    Service("packing_slip_model", "read", DocumentNumber, DocumentModel, packing_slip_model),
]

DECLARES = {"documents": [DocumentDecl(kind="pick_list", series="PK", model="pick_list_model"),
                          DocumentDecl(kind="packing_slip", series="PKG", model="packing_slip_model")]}
