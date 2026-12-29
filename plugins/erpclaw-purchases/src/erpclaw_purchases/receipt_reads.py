"""Read goods receipts by one number: a purchase receipt against an order, or an orderless goods receipt.

One read resolves a receipt number across both tables: a `PRN-` number comes from the purchases
tables, a `GR-` number through the stock plugin's goods-receipt read. The list merges both kinds,
newest first. Purchases never reads the stock receipt tables itself.
"""
from __future__ import annotations

from datetime import date

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import dialect
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result, Shown
from erpclaw_core.dates import display_day as _show
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.masters import find_supplier, suppliers
from erpclaw_core.money import fmt_qty, fmt_rate, quantize, to_decimal
from erpclaw_core.plugins import call_service

from .order_tables import purchase_order, purchase_order_line, purchase_receipt, purchase_receipt_line
from .progress import find_order, net_rate, receipt_line_totals

GET_NAME = "get_goods_receipt"
LIST_NAME = "list_goods_receipts"


def _stock(ctx: Ctx, service: str, payload: dict) -> dict:
    return call_service(ctx, "purchases", f"stock.{service}", payload)


def _money(value, currency: str) -> str:
    return format(quantize(to_decimal(value), currency), "f")


def _rate_spelling(rate, currency: str) -> str:
    """A rate as stored, never rounded: every place it has, no grouping."""
    return fmt_rate(to_decimal(rate), currency).replace(",", "")


def _as_date(value) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _names(ctx: Ctx, rows: list[dict], key: str, table) -> dict[str, str]:
    """Each id of `key` to its row's name, in one read."""
    ids = list({row[key] for row in rows if row.get(key)})
    if not ids:
        return {}
    return {row.id: row.name for named in dialect.id_filters(ctx.conn, table.c.id, ids)
            for row in ctx.conn.execute(select(table.c.id, table.c.name).where(
                table.c.company_id == ctx.company_id, named))}


def _receipt_rows(ctx: Ctx) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(purchase_receipt).where(
        purchase_receipt.c.company_id == ctx.company_id)).mappings()]


def _receipt_lines(ctx: Ctx, receipt_id: str) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(purchase_receipt_line).where(
        purchase_receipt_line.c.company_id == ctx.company_id,
        purchase_receipt_line.c.receipt_id == receipt_id).order_by(
        purchase_receipt_line.c.line_no)).mappings()]


def _order_numbers(ctx: Ctx, order_ids: list[str]) -> dict[str, str]:
    ids = list(set(order_ids))
    if not ids:
        return {}
    rows = ctx.conn.execute(select(purchase_order.c.id, purchase_order.c.number).where(
        purchase_order.c.company_id == ctx.company_id, purchase_order.c.id.in_(ids))).all()
    return {row.id: row.number for row in rows}


def find_purchase_receipt(ctx: Ctx, said: str) -> dict:
    """The purchase receipt the owner named: exact (case-insensitive) or the trailing-digits short form."""
    s = said.strip().upper()
    rows = _receipt_rows(ctx)
    exact = [r for r in rows if r["number"].upper() == s]
    if exact:
        return exact[0]
    tail = [r for r in rows if s.isdigit() and r["number"].endswith(f"-{int(s):05d}")]
    if len(tail) == 1:
        return tail[0]
    if not rows:
        raise Refusal("The books have no purchase receipts.", "receipt_unknown")
    if len(tail) >= 2:
        labels = [r["number"] for r in sorted(tail, key=lambda r: (r["receipt_date"], r["number"]), reverse=True)]
        choices = [{"label": lb, "ref": lb} for lb in labels[:10]]
        raise Refusal(f"More than one receipt ends in '{said}': {'; '.join(labels[:10])}. Which one?",
                      "receipt_unknown", options=labels[:10], field="receipt", choices=choices)
    newest = sorted(rows, key=lambda r: (r["receipt_date"], r["number"]), reverse=True)[:10]
    labels = [r["number"] for r in newest]
    choices = [{"label": lb, "ref": lb} for lb in labels]
    raise Refusal(f"I can't find receipt '{said}'. The newest receipts are: {'; '.join(labels)}. Which one?",
                  "receipt_unknown", options=labels, field="receipt", choices=choices)


def _lot_marks(ctx: Ctx, entry_ids: list[str]) -> dict[str, dict]:
    """Each stock entry id to its lot number and expiry day, in one call; empty when nothing has a lot or the
    stock app is off."""
    if not entry_ids:
        return {}
    try:
        out = _stock(ctx, "entry_marks", {"entry_ids": entry_ids})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return {}
    return {row["entry"]: row for row in out["entries"] if row.get("lot")}


def _purchase_detail(ctx: Ctx, receipt_id: str, currency: str) -> list[dict]:
    lines = _receipt_lines(ctx, receipt_id)
    order_lines = _order_line_items(ctx, [ln["order_line_id"] for ln in lines])
    item_names = _names(ctx, [{"item_id": v} for v in order_lines.values()], "item_id", m.item)
    marks = _lot_marks(ctx, [ln["stock_entry_id"] for ln in lines if ln.get("stock_entry_id")])
    detail = []
    for ln in lines:
        totals = receipt_line_totals(ctx, ln["id"])
        item_id = order_lines[ln["order_line_id"]]
        one = {"line": ln["line_no"], "item": item_names[item_id],
               "received": fmt_qty(to_decimal(ln["received"])),
               "accepted": fmt_qty(to_decimal(ln["accepted"])),
               "rejected": fmt_qty(to_decimal(ln["rejected"])),
               "rate": _rate_spelling(totals["rate"], currency),
               "value": _money(ln["amount"], currency),
               "reason": ln["reason"], "returned": fmt_qty(totals["returned"]),
               "_value": to_decimal(ln["amount"])}
        if ln.get("tax_left_out") is not None and to_decimal(ln["tax_left_out"]) > 0:
            # the taxes in the order's price that the value leaves out: the bill claims them
            one["tax_left_out"] = _money(ln["tax_left_out"], currency)
        mark = marks.get(ln.get("stock_entry_id"))
        if mark is not None:
            one["lot"] = mark["lot"]
            if mark.get("expiry"):
                one["expiry"] = mark["expiry"]
        detail.append(one)
    return detail


def _order_line_items(ctx: Ctx, order_line_ids: list[str]) -> dict[str, str]:
    """Each order line id to its item id."""
    ids = list(set(order_line_ids))
    rows = ctx.conn.execute(select(purchase_order_line.c.id, purchase_order_line.c.item_id).where(
        purchase_order_line.c.company_id == ctx.company_id, purchase_order_line.c.id.in_(ids))).all()
    return {row.id: row.item_id for row in rows}


def _goods_detail(ctx: Ctx, number: str) -> tuple[dict, list[dict]]:
    out = _stock(ctx, "goods_receipts", {"number": number})
    if not out["receipts"]:
        raise Refusal(f"I can't find receipt '{number}'.", "receipt_unknown")
    header = out["receipts"][0]
    item_names = _names(ctx, [{"item_id": ln["item"]} for ln in header["lines"]], "item_id", m.item)
    currency = header["currency"]
    detail = []
    for ln in header["lines"]:
        qty = fmt_qty(to_decimal(ln["qty"]))
        rate = _rate_spelling(net_rate({"amount": ln["value"], "quantity": ln["qty"]}), currency)
        detail.append({"line": ln["line"], "item": item_names[ln["item"]], "received": qty, "accepted": qty,
                       "rejected": fmt_qty(0), "rate": rate,
                       "value": _money(ln["value"], currency), "reason": None,
                       "_value": to_decimal(ln["value"])})
        if ln.get("lot"):
            detail[-1]["lot"] = ln["lot"]
            if ln.get("expiry"):
                detail[-1]["expiry"] = ln["expiry"]
    receipt = {"number": header["number"], "kind": "goods_received", "order": None,
               "supplier": _names(ctx, [{"supplier_id": header["supplier"]}], "supplier_id", m.party).get(
                   header["supplier"], header["supplier"]),
               "date": _as_date(header["posting_date"]), "total": to_decimal(header["total"]),
               "currency": currency, "status": "reversed" if header["reversed"] else "open"}
    return receipt, detail


class GetGoodsReceipt(Input):
    receipt: str = Field(max_length=30, description=(
        "The receipt's number as the owner said it: a purchase receipt (PRN-2026-00001) or an "
        "orderless goods receipt (GR-2026-00001)."))


def run_get(ctx: Ctx, inp: GetGoodsReceipt) -> Result:
    said = inp.receipt.strip()
    if said.upper().startswith("GR"):
        receipt, lines = _goods_detail(ctx, said.upper())
    else:
        found = find_purchase_receipt(ctx, said)
        lines = _purchase_detail(ctx, found["id"], found["currency"])
        orders = _order_numbers(ctx, [found["order_id"]])
        suppliers = _names(ctx, [{"supplier_id": found["supplier_id"]}], "supplier_id", m.party)
        receipt = {"number": found["number"], "kind": "purchase_receipt", "order": orders[found["order_id"]],
                   "supplier": suppliers.get(found["supplier_id"], found["supplier_id"]),
                   "date": found["receipt_date"], "total": to_decimal(found["total"]),
                   "currency": found["currency"], "status": found["status"]}
    currency = receipt["currency"]
    sh = Shown(currency)
    total_text = f"{sh.amount(receipt['total'], 'total')} {currency}"
    if receipt["kind"] == "purchase_receipt":
        head = (f"Purchase receipt {receipt['number']} for order {receipt['order']} from {receipt['supplier']}, "
                f"dated {_show(receipt['date'])}: total {total_text}, {receipt['status']}.")
    else:
        head = (f"Goods receipt {receipt['number']} from {receipt['supplier']}, "
                f"dated {_show(receipt['date'])}: total {total_text}, {receipt['status']}.")
    text = [head]
    for ln in lines:
        value_text = f"{sh.amount(ln['_value'], 'line_value', str(ln['line']))} {currency}"
        row = (f"  Line {ln['line']}: {ln['item']}, received {ln['received']}, accepted {ln['accepted']}, "
               f"rejected {ln['rejected']}, rate {ln['rate']}, value {value_text}")
        if ln.get("tax_left_out"):
            row += f" ({ln['tax_left_out']} tax in the price left out)"
        if ln.get("reason"):
            row += f", {ln['reason']}"
        if "returned" in ln:
            row += f", returned {ln['returned']}"
        if ln.get("lot"):
            row += f", lot {ln['lot']}"
            if ln.get("expiry"):
                row += f", expires {_show(ln['expiry'])}"
        text.append(row)
    data = {"number": receipt["number"], "kind": receipt["kind"], "order": receipt["order"],
            "supplier": receipt["supplier"], "date": receipt["date"].isoformat(),
            "total": _money(receipt["total"], currency), "status": receipt["status"],
            "lines": [{k: v for k, v in ln.items() if not k.startswith("_")} for ln in lines]}
    return Result("\n".join(text), data, [total_text], sh.amounts)


class ListGoodsReceipts(Input):
    supplier: str | None = Field(default=None, max_length=200, description=(
        "Supplier name, if the owner named one."))
    order: str | None = Field(default=None, max_length=30, description=(
        "A purchase order number, to list only its receipts."))


def _purchase_list_rows(ctx: Ctx, supplier_id: str | None, order_id: str | None) -> list[dict]:
    rows = _receipt_rows(ctx)
    if supplier_id is not None:
        rows = [r for r in rows if r["supplier_id"] == supplier_id]
    if order_id is not None:
        rows = [r for r in rows if r["order_id"] == order_id]
    # The names by subqueries over the receipts, not one parameter for each receipt.
    receipts = purchase_receipt.c.company_id == ctx.company_id
    orders = {r.id: r.number for r in ctx.conn.execute(select(purchase_order.c.id, purchase_order.c.number).where(
        purchase_order.c.company_id == ctx.company_id,
        purchase_order.c.id.in_(select(purchase_receipt.c.order_id).where(receipts))))}
    suppliers = {r.id: r.name for r in ctx.conn.execute(select(m.party.c.id, m.party.c.name).where(
        m.party.c.company_id == ctx.company_id,
        m.party.c.id.in_(select(purchase_receipt.c.supplier_id).where(receipts))))}
    return [{"number": r["number"], "kind": "purchase_receipt", "date": r["receipt_date"],
             "supplier": suppliers.get(r["supplier_id"], r["supplier_id"]), "order": orders[r["order_id"]],
             "total": to_decimal(r["total"]), "currency": r["currency"], "status": r["status"]} for r in rows]


def _goods_list_rows(ctx: Ctx, supplier_ids: list[str]) -> tuple[list[dict], list[str]]:
    """Each supplier's orderless receipts through the stock read, with a note for each capped at 50."""
    rows, capped = [], []
    for supplier_id in supplier_ids:
        out = _stock(ctx, "goods_receipts", {"supplier": supplier_id})
        receipts = out["receipts"]
        if len(receipts) == 50:
            capped.append(supplier_id)
        for header in receipts:
            rows.append({"number": header["number"], "kind": "goods_received",
                         "date": _as_date(header["posting_date"]), "supplier_id": header["supplier"],
                         "order": None, "total": to_decimal(header["total"]), "currency": header["currency"],
                         "status": "reversed" if header["reversed"] else "open"})
    suppliers = _names(ctx, [{"supplier_id": r["supplier_id"]} for r in rows], "supplier_id", m.party)
    for row in rows:
        row["supplier"] = suppliers.get(row["supplier_id"], row["supplier_id"])
        del row["supplier_id"]
    return rows, capped


def run_list(ctx: Ctx, inp: ListGoodsReceipts) -> Result:
    who, supplier_id, supplier_name = "", None, None
    if inp.supplier is not None:
        supplier = find_supplier(ctx, inp.supplier)
        supplier_id, supplier_name = supplier["id"], supplier["name"]
        who = f" for {supplier_name}"
    order_id, order_number = None, None
    if inp.order is not None:
        order = find_order(ctx, inp.order)
        order_id, order_number = order["id"], order["number"]
        who += f" on {order_number}"
    rows = _purchase_list_rows(ctx, supplier_id, order_id)
    capped: list[str] = []
    if order_id is None:
        if supplier_id is not None:
            supplier_ids = [supplier_id]
        else:
            supplier_ids = [s["id"] for s in suppliers(ctx)]
        goods, capped_ids = _goods_list_rows(ctx, supplier_ids)
        rows += goods
        if capped_ids:
            capped = [_names(ctx, [{"supplier_id": sid} for sid in capped_ids], "supplier_id", m.party).get(
                sid, sid) for sid in capped_ids]
    rows.sort(key=lambda r: (r["date"], r["number"]), reverse=True)
    if not rows:
        return Result(f"Goods receipts{who}: none.", {"count": 0, "rows": []})
    more = len(rows) > 50
    shown = rows[:50]
    head = f"Goods receipts{who}: {len(shown)}"
    if more:
        head += " (first 50 shown; ask for one supplier to narrow it)"
    if capped:
        head += f" (only the newest 50 goods receipts are listed for {', '.join(sorted(set(capped)))})"
    text = [head + "."]
    amounts = []
    for row in shown:
        sh = Shown(row["currency"])
        total_text = f"{sh.amount(row['total'], 'total', row['number'])} {row['currency']}"
        order_text = row["order"] or "no order"
        text.append(f"  {row['number']}  {_show(row['date'])}  {row['supplier']:<18}  {order_text:<14}  "
                    f"{total_text:>14}  {row['status']}")
        amounts += sh.amounts
    data = {"count": len(shown),
            "rows": [{"number": r["number"], "kind": r["kind"], "date": r["date"].isoformat(),
                      "supplier": r["supplier"], "order": r["order"],
                      "total": _money(r["total"], r["currency"]), "status": r["status"]} for r in shown]}
    return Result("\n".join(text), data, [], amounts)


GET_CONTRACT = Contract(GET_NAME, "purchases", "read",
    "Show one goods receipt by its number: a purchase receipt against an order (PRN) or an orderless "
    "goods receipt (GR), with its lines, rejects and returns.",
    GetGoodsReceipt, run=run_get, amounts=("total", "line_value"))

LIST_CONTRACT = Contract(LIST_NAME, "purchases", "read",
    "List goods receipts, newest first: purchase receipts against orders (PRN) and orderless goods "
    "receipts (GR), for one supplier or one order.",
    ListGoodsReceipts, run=run_list, amounts=("total",))

CONTRACTS = [GET_CONTRACT, LIST_CONTRACT]
SERVICES: list = []
REPORTS: list = []

DECLARES: dict = {
    "tool_areas": {GET_NAME: ToolPlace(area="purchase_orders", place=140),
                   LIST_NAME: ToolPlace(area="purchase_orders", place=150)},
    "uses": ["stock.goods_receipts?", "stock.entry_marks?"],
}
