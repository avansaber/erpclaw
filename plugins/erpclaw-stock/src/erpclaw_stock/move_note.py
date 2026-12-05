"""The transfer note: one stock move as a numbered document on the hub.

This plugin declares the document and builds its model; the hub renders it and serves its PDF by number. The model
names the move's warehouses, its request and its value at book cost, with a table of the goods sent: item, lot,
serial, quantity and unit. Money stays in the references, never in the table. A cancelled move keeps its note,
marked as cancelled.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.declarations import DocumentDecl
from erpclaw_core.documents import DocumentModel, Table, TableColumn
from erpclaw_core.money import fmt, fmt_qty

from . import serials, service as s, tables as t
from .moves import SERIES, VOUCHER

NAME = "move_note_model"
COLUMNS = [TableColumn(key="item", title="Item", width=4), TableColumn(key="lot", title="Lot", width=3),
           TableColumn(key="serial", title="Serial", width=3),
           TableColumn(key="quantity", title="Quantity", width=2, align="right"),
           TableColumn(key="unit", title="Unit", width=2)]


class MoveNumber(ServiceModel):
    number: str


def move_note_model(ctx: Ctx, inp: MoveNumber) -> dict:
    """The hub model of one move by its number; any other number refuses `document_unknown`."""
    shown = inp.number.strip()
    voucher = ctx.conn.execute(select(t.voucher).where(
        t.voucher.c.company_id == ctx.company_id, t.voucher.c.number == shown,
        t.voucher.c.kind == "move")).mappings().first()
    if voucher is None:
        raise Refusal(f"I can't find document '{shown}'.", "document_unknown")
    move = ctx.conn.execute(select(t.move).where(
        t.move.c.company_id == ctx.company_id, t.move.c.voucher_id == voucher["id"])).mappings().one()
    entries = [dict(r) for r in ctx.conn.execute(select(t.entry).where(
        t.entry.c.company_id == ctx.company_id, t.entry.c.voucher_id == voucher["id"]
    ).order_by(t.entry.c.line_no, t.entry.c.seq)).mappings()]
    sent = [e for e in entries if e["voucher_type"] == VOUCHER and e["direction"] == "out"]
    lot_ids = sorted({e["lot_id"] for e in sent if e["lot_id"] is not None})
    lot_numbers = dict(ctx.conn.execute(select(t.lot.c.id, t.lot.c.number).where(
        t.lot.c.company_id == ctx.company_id, t.lot.c.id.in_(lot_ids))).all()) if lot_ids else {}
    serial_numbers = serials.numbers(ctx, [e["serial_id"] for e in sent if e["serial_id"] is not None])
    rows = []
    for entry in sent:
        item = s.company_item(ctx, entry["item_id"])
        rows.append({"item": item["name"], "lot": lot_numbers.get(entry["lot_id"], ""),
                     "serial": serial_numbers.get(entry["serial_id"], ""), "quantity": fmt_qty(entry["qty"]),
                     "unit": item["unit"]})
    references = [f"From: {s.warehouse(ctx, move['source_warehouse_id'])['name']}",
                  f"To: {s.warehouse(ctx, move['target_warehouse_id'])['name']}"]
    if move["request_id"] is not None:
        request = ctx.conn.execute(select(t.request.c.number).where(
            t.request.c.company_id == ctx.company_id, t.request.c.id == move["request_id"])).scalar_one()
        references.append(f"Request: {request}")
    value = sum((e["value"] for e in sent), s.ZERO)
    references.append(f"Value at book cost: {fmt(value, ctx.currency)} {ctx.currency}")
    return DocumentModel(kind=VOUCHER, template="stock-move-note/1", title="Stock move", number=voucher["number"],
                         date=voucher["posting_date"], currency=ctx.currency, file_word="Stock-Move",
                         mark=None if s.live_entries(entries) else "Cancelled", references=references,
                         table=Table(columns=COLUMNS, rows=rows), closing=False).model_dump(mode="json")


SERVICE = Service(NAME, "read", MoveNumber, DocumentModel, move_note_model)

CONTRACTS = []
SERVICES = [SERVICE]

DECLARES = {
    "documents": [DocumentDecl(kind=VOUCHER, series=SERIES, model=NAME)],
}
