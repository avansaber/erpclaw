"""One lot from receipt to sale, and where one serial number is, each document by its number.

Two reads over the stock ledger. A lot is traced by its number, with an optional
item for when lots of two items share the number; a serial number the same way.
Every live entry of the lot or the serial shows, grouped by document and
direction in the order the goods moved. A cancelled document moved nothing, so
each reversed entry and its mirror stay out.

Stock's own documents resolve through the stock number lookup; another plugin's
through its number service. When that plugin is off, the document shows as its
kind in words, never an id.
"""
from __future__ import annotations

from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Amount, Contract, Input, Result
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.document_numbers import numbers_for
from erpclaw_core.masters import find_item
from erpclaw_core.money import fmt_qty
from erpclaw_core.plugins import manifest_of

from . import numbers, service, tables as t
from .lots import find_lot_in_books
from .service import live_entries


ZERO = Decimal(0)

# Voucher types answered by another plugin's number service, with the words shown when it is off.
SALES_TYPES = {"sales_invoice": "a sales invoice", "sales_delivery": "a sales delivery",
               "sales_credit_note": "a sales credit note"}
PURCHASE_TYPES = {"purchase_receipt": "a purchase receipt", "purchase_return": "a purchase return"}
WORDS = {"supplier_bill": "a supplier bill", "supplier_credit": "a supplier credit",
         "stock_goods_received": "a goods receipt", "stock_move": "a stock move",
         "stock_count": "a stock count", "stock_write_off": "a stock write-off",
         "stock_opening": "opening stock", "stock_receipt": "a stock receipt",
         **SALES_TYPES, **PURCHASE_TYPES}

# An out by one of these left for a customer; by a supplier return it went back.
SALE_OUTS = ("sales_invoice", "sales_delivery")


def voucher_words(voucher_type: str) -> str:
    """The kind of document in words, never an id, for a pair no service answers."""
    if voucher_type in WORDS:
        return WORDS[voucher_type]
    return "a " + voucher_type.replace("_", " ")


def document_numbers(ctx: Ctx, pairs: list[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """Each pair's document number, or its kind in words when no service answers it.

    Stock's own vouchers through the stock lookup; the rest through the
    declared lookups. A plugin that is off leaves its pairs in words.
    """
    wanted = list(dict.fromkeys(pairs))
    found: dict[tuple[str, str], str] = {}
    if wanted:
        out = numbers.voucher_numbers_fn(ctx, numbers.VoucherNumbersIn(
            pairs=[numbers.VoucherPair(voucher_type=vt, voucher_id=vid) for vt, vid in wanted]))
        for row in out["numbers"]:
            found[(row["voucher_type"], row["voucher_id"])] = row["number"]
    missing = {pair for pair in wanted if pair not in found}
    if missing and manifest_of("stock") is not None:
        found.update(numbers_for(ctx, "stock", missing))
    return {pair: found.get(pair, voucher_words(pair[0])) for pair in wanted}


def _item_name(ctx: Ctx, item_id: str) -> str:
    return ctx.conn.execute(select(m.item.c.name).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == item_id)).scalar_one()


def _matching(rows: list[dict], number: str) -> list[dict]:
    """The rows whose number is the one named, compared without case in Python."""
    key = number.strip().casefold()
    return [r for r in rows if (r["number"] or "").strip().casefold() == key]


def _resolve(rows: list[dict], ctx: Ctx, number: str, item: str | None, kind: str) -> dict:
    """The one row of its kind: unknown when none matches, a question naming the
    items when rows of two items share the number and none was named."""
    if not number.strip():
        raise Refusal(f"Which {kind}?", f"{kind}_unknown")
    matches = _matching(rows, number)
    if not matches:
        raise Refusal(f"I can't find a {kind} called '{number}'.", f"{kind}_unknown")
    if item is not None:
        want = find_item(ctx, item)["id"]
        matches = [r for r in matches if r["item_id"] == want]
        if not matches:
            raise Refusal(f"I can't find a {kind} called '{number}'.", f"{kind}_unknown")
    items = {r["item_id"] for r in matches}
    if len(items) > 1:
        names = sorted(_item_name(ctx, i) for i in items)
        raise Refusal(f"More than one item has a {kind} called '{number}': {', '.join(names)}. Which item?",
                      f"{kind}_ambiguous", options=names, field="item",
                      choices=[{"label": n, "ref": n} for n in names])
    return matches[0]


def _resolve_lot(ctx: Ctx, number: str, item: str | None) -> dict:
    if item is not None:
        return find_lot_in_books(ctx, number, find_item(ctx, item)["id"])
    return find_lot_in_books(ctx, number)


def _resolve_serial(ctx: Ctx, number: str, item: str | None) -> dict:
    rows = [dict(r) for r in ctx.conn.execute(select(t.serial).where(
        t.serial.c.company_id == ctx.company_id)).mappings()]
    return _resolve(rows, ctx, number, item, "serial")


def _lot_entries(ctx: Ctx, lot: dict) -> list[dict]:
    rows = ctx.conn.execute(select(t.entry).where(
        t.entry.c.company_id == ctx.company_id, t.entry.c.item_id == lot["item_id"],
        t.entry.c.lot_id == lot["id"]).order_by(t.entry.c.posting_date, t.entry.c.seq)).mappings()
    return [dict(r) for r in rows]


def _serial_entries(ctx: Ctx, serial: dict) -> list[dict]:
    rows = ctx.conn.execute(select(t.entry).where(
        t.entry.c.company_id == ctx.company_id, t.entry.c.item_id == serial["item_id"],
        t.entry.c.serial_id == serial["id"]).order_by(t.entry.c.posting_date, t.entry.c.seq)).mappings()
    return [dict(r) for r in rows]


def grouped(entries: list[dict]) -> list[tuple[tuple[str, str, str], Decimal]]:
    """Live entries summed for each document and direction, in movement order."""
    totals: dict[tuple[str, str, str], Decimal] = {}
    order: dict[tuple[str, str, str], tuple] = {}
    for e in entries:
        key = (e["voucher_type"], e["voucher_id"], e["direction"])
        totals[key] = totals.get(key, ZERO) + e["qty"]
        order.setdefault(key, (e["posting_date"], e["created_at"], e["seq"]))
    return sorted(totals.items(), key=lambda kv: (order[kv[0]], kv[0][0], kv[0][1],
                                                 0 if kv[0][2] == "out" else 1))


def _quantity(what: str, of: str, qty: Decimal, currency: str) -> Amount:
    """A counted quantity as an exact text; the answer check reads it as typed."""
    return Amount(what=what, of=of, value=fmt_qty(qty), currency=currency, kind="quantity")


def trace_text(number: str, item: str, expiry, legs: list[str], balance: Decimal, sales: bool) -> str:
    """The lot's story in one paragraph: each leg in order, what is on hand, and
    where the customer of a sale is found."""
    head = f"Lot {number} of {item}"
    if expiry is not None:
        head += f", expiring {expiry.strftime('%d %b %Y')}"
    text = f"{head}: {'; '.join(legs) if legs else 'no movements'}. {fmt_qty(balance)} on hand."
    if sales:
        text += " Open each invoice for its customer."
    return text


def serial_text(number: str, item: str, status: str, warehouse: str, legs: list[str]) -> str:
    """The serial number's state and its legs in order."""
    state = {"on_hand": f"on hand in {warehouse}", "sold": f"sold from {warehouse}",
             "written_off": f"written off from {warehouse}",
             "returned": f"returned to the supplier from {warehouse}"}[status]
    return f"Serial {number} of {item}: {state}. {'; '.join(legs) if legs else 'no movements'}."


def serial_status(live: list[dict]) -> tuple[str, str]:
    """A serial number's status and warehouse from its live entries: on hand when
    more came in than left, else by what its last entry out was."""
    ins = [e for e in live if e["direction"] == "in"]
    outs = [e for e in live if e["direction"] == "out"]
    if len(ins) > len(outs):
        last = max(ins, key=lambda e: (e["posting_date"], e["created_at"], e["id"]))
        return "on_hand", last["warehouse_id"]
    last = max(outs, key=lambda e: (e["posting_date"], e["created_at"], e["id"]))
    if last["voucher_type"] in SALE_OUTS:
        return "sold", last["warehouse_id"]
    if last["voucher_type"] == "purchase_return":
        return "returned", last["warehouse_id"]
    return "written_off", last["warehouse_id"]


class TraceLot(Input):
    lot: str = Field(description="The lot number to trace.", max_length=60)
    item: str | None = Field(default=None, description="The item, when two items share the lot number.",
                             max_length=200)


class GetSerial(Input):
    serial: str = Field(description="The serial number to trace.", max_length=60)
    item: str | None = Field(default=None, description="The item, when two items share the serial number.",
                             max_length=200)


def run_trace_lot(ctx: Ctx, inp: TraceLot) -> Result:
    lot = _resolve_lot(ctx, inp.lot, inp.item)
    item = _item_name(ctx, lot["item_id"])
    groups = grouped(live_entries(_lot_entries(ctx, lot)))
    docs = document_numbers(ctx, [(vt, vid) for (vt, vid, _), _ in groups])
    amounts, legs = [], []
    for (voucher_type, voucher_id, direction), qty in groups:
        doc = docs[(voucher_type, voucher_id)]
        amounts.append(_quantity(direction, f"{doc} {direction}", qty, ctx.currency))
        legs.append(f"{direction} {fmt_qty(qty)} by {doc}")
    balance = sum((qty if direction == "in" else -qty) for (_, _, direction), qty in groups)
    sales = any(voucher_type in SALES_TYPES for (voucher_type, _, _), _ in groups)
    return Result(trace_text(lot["number"], item, lot["expiry_date"], legs, balance, sales),
                  {"lot": lot["number"], "item": item, "balance": fmt_qty(balance)},
                  [fmt_qty(qty) for _, qty in groups], amounts)


def run_get_serial(ctx: Ctx, inp: GetSerial) -> Result:
    serial = _resolve_serial(ctx, inp.serial, inp.item)
    item = _item_name(ctx, serial["item_id"])
    live = live_entries(_serial_entries(ctx, serial))
    if live:
        status, warehouse_id = serial_status(live)
    else:  # every movement reversed: the number is free, shown where it was last
        entries = _serial_entries(ctx, serial)
        last = max(entries, key=lambda e: (e["posting_date"], e["created_at"], e["id"]))
        status, warehouse_id = "on_hand", last["warehouse_id"]
    warehouse = service.warehouse(ctx, warehouse_id)["name"]
    groups = grouped(live)
    docs = document_numbers(ctx, [(vt, vid) for (vt, vid, _), _ in groups])
    amounts, legs = [], []
    for (voucher_type, voucher_id, direction), qty in groups:
        doc = docs[(voucher_type, voucher_id)]
        amounts.append(_quantity(direction, doc, qty, ctx.currency))
        legs.append(f"{direction} {fmt_qty(qty)} by {doc}")
    return Result(serial_text(serial["number"], item, status, warehouse, legs),
                  {"serial": serial["number"], "item": item, "status": status, "warehouse": warehouse},
                  [fmt_qty(qty) for _, qty in groups], amounts)


TRACE_LOT = Contract("trace_lot", "stock", "read",
                     "Trace one lot from receipt to sale: every document that moved it with quantities, "
                     "and what is on hand.",
                     TraceLot, run=run_trace_lot, amounts=("in", "out"))
GET_SERIAL = Contract("get_serial", "stock", "read",
                      "Where one serial number is and every move it made, each document by its number.",
                      GetSerial, run=run_get_serial, amounts=("in", "out"))

CONTRACTS = [TRACE_LOT, GET_SERIAL]
SERVICES: list = []
DECLARES = {
    "tool_areas": {"trace_lot": ToolPlace(area="stock_setup", place=50),
                   "get_serial": ToolPlace(area="stock_setup", place=60)},
    "uses": ["sales.voucher_numbers?", "purchases.voucher_numbers?"],
}
