"""The goods-receipt read of the stock contract (stock/3, additive): one receipt by its number, or a supplier's
receipts newest first. The document's owner reads what was received through this instead of the stock tables. It
writes nothing. Each line carries its lot, expiry, unit and serial (a receipt of serials reads as one entry line for
each unit); the bin is not in ERPClaw yet and is left out for now.
"""
from __future__ import annotations

import re

from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel

from . import CardRow, Omitting
from . import lots as lotmod
from . import serials
from . import service as s
from . import tables as t


class GoodsReceiptsIn(ServiceModel):
    number: str | None = None
    supplier: str | None = None
    paid_now: bool = False


class ReceiptLineOut(Omitting):
    line: int
    item: str
    warehouse: str
    qty: str
    value: str
    entry: str
    returned: str
    lot: str | None = None
    serial: str | None = None
    expiry: str | None = None  # an ISO date once filled (outputs cross as plain data, never date objects)
    unit: str | None = None
    bin: str | None = None


class ReceiptOut(Omitting):
    number: str
    voucher: str
    posting_date: str  # ISO; outputs cross as plain data, never date objects
    supplier: str
    settlement: str
    account: str
    total: str
    currency: str
    reversed: bool
    lines: list[ReceiptLineOut]
    card_rows: list[CardRow] | None = None


class GoodsReceiptsOut(ServiceModel):
    receipts: list[ReceiptOut]


def _line(ctx: Ctx, row: dict) -> dict:
    back_qty, _ = s.returned_against(ctx, row["id"])
    out: dict = {"line": row["line_no"], "item": row["item_id"], "warehouse": row["warehouse_id"],
                 "qty": s.qty_text(row["qty"]), "value": s.money_text(row["value"], ctx.currency),
                 "entry": row["id"], "returned": s.qty_text(back_qty)}
    try:
        lot_id = row.get("lot_id")
        if lot_id is None and lotmod._entry_lot_cols(ctx):
            from sqlalchemy import column, table as sa_table

            ent = sa_table("stock_ledger_entry", column("id"), column("company_id"),
                           column("lot_id"), column("unit"), column("unit_qty"))
            extra = ctx.conn.execute(
                select(ent.c.lot_id, ent.c.unit).where(
                    ent.c.company_id == ctx.company_id, ent.c.id == row["id"])
            ).mappings().first()
            if extra is not None:
                lot_id = extra["lot_id"]
                if extra["unit"]:
                    out["unit"] = extra["unit"]
        elif row.get("unit"):
            out["unit"] = row["unit"]
        if lot_id is not None and lotmod._has_table(ctx, "stock_lot"):
            lrow = ctx.conn.execute(
                select(lotmod.lot.c.number, lotmod.lot.c.expiry_date).where(
                    lotmod.lot.c.company_id == ctx.company_id, lotmod.lot.c.id == lot_id)
            ).mappings().first()
            if lrow is not None:
                out["lot"] = lrow["number"]
                if lrow["expiry_date"] is not None:
                    out["expiry"] = lrow["expiry_date"].isoformat()
    except Exception:
        pass
    if row.get("serial_id") is not None:
        out["serial"] = serials.numbers(ctx, [row["serial_id"]])[row["serial_id"]]
    return out


def _receipt(ctx: Ctx, header: dict) -> dict:
    voucher = ctx.conn.execute(select(t.voucher).where(t.voucher.c.id == header["voucher_id"])).mappings().one()
    rows = ctx.conn.execute(select(t.entry).where(t.entry.c.company_id == ctx.company_id,
                                                 t.entry.c.voucher_id == header["voucher_id"],
                                                 t.entry.c.reverses_entry_id.is_(None)
                                                 ).order_by(t.entry.c.line_no, t.entry.c.seq)).mappings().all()
    ids = [r["id"] for r in rows]
    is_reversed = bool(ids) and ctx.conn.execute(select(t.entry.c.id).where(
        t.entry.c.reverses_entry_id.in_(ids))).first() is not None
    total = sum((r["value"] for r in rows), s.ZERO)
    return {"number": header["number"], "voucher": header["voucher_id"],
            "posting_date": voucher["posting_date"].isoformat(), "supplier": header["supplier_id"],
            "settlement": header["settlement"], "account": header["account_id"],
            "total": s.money_text(total, ctx.currency), "currency": ctx.currency, "reversed": is_reversed,
            "lines": [_line(ctx, dict(r)) for r in rows]}


def goods_receipts(ctx: Ctx, inp: GoodsReceiptsIn) -> dict:
    """One goods receipt by its number, or a supplier's receipts newest first (at most 50). With `paid_now` the
    supplier's receipts that were paid at once, all of them with no cap."""
    if inp.paid_now and inp.supplier is None:
        raise Refusal("Name the supplier to list the receipts paid at once for.", "receipt_lookup_missing")
    if inp.number is not None and inp.supplier is not None:
        raise Refusal("Name either the receipt number or the supplier, not both.", "receipt_lookup_both")
    if inp.number is None and inp.supplier is None:
        raise Refusal("Name the receipt number or the supplier to list.", "receipt_lookup_missing")
    if inp.number is not None:
        header = ctx.conn.execute(select(t.goods_received).where(
            t.goods_received.c.company_id == ctx.company_id,
            t.goods_received.c.number == inp.number)).mappings().first()
        if header is None:
            raise Refusal(f"There is no goods receipt {inp.number}.", "receipt_unknown", number=inp.number)
        headers = [dict(header)]
    else:
        supplier = ctx.conn.execute(select(m.party.c.id).where(m.party.c.company_id == ctx.company_id,
                                                              m.party.c.id == inp.supplier,
                                                              m.party.c.kind == "supplier")).first()
        if supplier is None:
            raise Refusal(f"{ctx.company_name} has no such supplier.", "supplier_unknown", supplier=inp.supplier)
        query = select(t.goods_received).join(
            t.voucher, t.voucher.c.id == t.goods_received.c.voucher_id).where(
            t.goods_received.c.company_id == ctx.company_id,
            t.goods_received.c.supplier_id == inp.supplier).order_by(
            t.voucher.c.created_at.desc(), t.goods_received.c.number.desc())
        if inp.paid_now:
            query = query.where(t.goods_received.c.settlement == "paid_now")
        else:
            query = query.limit(50)
        headers = [dict(r) for r in ctx.conn.execute(query).mappings()]
    return {"receipts": [_receipt(ctx, h) for h in headers]}


GOODS_RECEIPTS = Service("goods_receipts", "read", GoodsReceiptsIn, GoodsReceiptsOut, goods_receipts)


class ReceiptOfVoucherIn(ServiceModel):
    voucher_id: str


class ReceiptOfVoucherOut(ServiceModel):
    number: str | None


def receipt_of_voucher(ctx: Ctx, inp: ReceiptOfVoucherIn) -> dict:
    """Finds the goods receipt number for a stock voucher id."""
    if re.search(r"[\x00\ud800-\udfff]", inp.voucher_id):
        return {"number": None}
    receipt = t.goods_received.c
    number = ctx.conn.execute(select(receipt.number).where(
        receipt.company_id == ctx.company_id, receipt.voucher_id == inp.voucher_id)).scalar_one_or_none()
    return {"number": number}


RECEIPT_OF_VOUCHER = Service("receipt_of_voucher", "read", ReceiptOfVoucherIn, ReceiptOfVoucherOut, receipt_of_voucher)
