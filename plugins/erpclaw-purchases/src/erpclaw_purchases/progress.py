"""A purchase order's progress and status, computed from its rows, never stored.

Every card that moves an order (a receipt, its cancel, a return, a bill, a
credit, a cover, a mail, a confirmation, a change) recomputes the status in
its own transaction through `recompute_status`, which writes only when the
status changes. Progress itself is read fresh every time: ordered, received,
rejected, returned, billed and credited per line, with the received, billed
and cleared values and the line's 2300 rest.
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, localcontext

from sqlalchemy import select

from erpclaw_core import ledger, masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.plugins import call_service
from erpclaw_core.money import fmt, fmt_qty, fmt_rate, quantize, to_decimal

from . import order_tables as ot
from .tables import purchase_bill, purchase_bill_line

ZERO = Decimal(0)


def _order_labels(ctx: Ctx, orders: list[dict]) -> tuple[list[str], list[dict]]:
    """Each order as a choice labels it: its number, supplier and total."""
    names = dict(ctx.conn.execute(select(m.party.c.id, m.party.c.name).where(
        m.party.c.company_id == ctx.company_id)).all())
    labels = []
    for order in orders:
        supplier = names.get(order["supplier_id"], order["supplier_id"])
        old = f"old {order['import_ref']}, " if order.get("import_ref") else ""
        labels.append(f"{order['number']} ({old}{supplier}, {fmt(order['total'], order['currency'])} "
                        f"{order['currency']})")
    return labels, [{"label": lb, "ref": order["number"]} for lb, order in zip(labels, orders)]


def find_order(ctx: Ctx, said: str) -> dict:
    """The purchase order the owner named: exact (case-insensitive), else the number it had in earlier books,
    else the trailing-digits short form. An exact number, and a short number fitting one
    order, return that order whatever its status, so the caller can say why it
    does not fit. A short number fitting two or more orders, and a number
    fitting nothing, come back with choices: the fitting orders, else the
    newest orders by date, at most 10."""
    s = said.strip().upper()
    rows = [dict(r) for r in ctx.conn.execute(select(ot.purchase_order).where(
        ot.purchase_order.c.company_id == ctx.company_id)).mappings()]
    exact = [r for r in rows if r["number"].upper() == s]
    if exact:
        return exact[0]
    # the number it had in earlier books, before the last digits
    earlier = [r for r in rows if (r.get("import_ref") or "").strip().upper() == s]
    if len(earlier) == 1:
        return earlier[0]
    tail = [r for r in rows if s.isdigit() and r["number"].endswith(f"-{int(s):05d}")]
    if len(tail) == 1 and not earlier:
        return tail[0]
    if len(tail) >= 2 or earlier:
        fitting = sorted(earlier or tail, key=lambda r: (r["order_date"], r["number"]), reverse=True)[:10]
        labels, choices = _order_labels(ctx, fitting)
        what = "has the old number" if earlier else "ends in"
        raise Refusal(f"More than one order {what} '{said}': {'; '.join(labels)}. Which one?",
                      "order_unknown", options=labels, field="order", choices=choices)
    if not rows:
        raise Refusal("The books have no purchase orders.", "order_unknown")
    newest = sorted(rows, key=lambda r: (r["order_date"], r["number"]), reverse=True)[:10]
    labels, choices = _order_labels(ctx, newest)
    raise Refusal(f"I can't find order '{said}'. The newest orders are: {'; '.join(labels)}. Which one?",
                  "order_unknown", options=labels, field="order", choices=choices)


def lock_order(ctx: Ctx, order_id: str) -> dict:
    row = ctx.conn.execute(ledger.for_update(ctx, select(ot.purchase_order).where(
        ot.purchase_order.c.company_id == ctx.company_id, ot.purchase_order.c.id == order_id))).mappings().first()
    if row is None:
        raise Refusal("That purchase order does not exist in this company.", "order_unknown")
    return dict(row)


def order_lines(ctx: Ctx, order_id: str) -> list[dict]:
    """An order's lines in their order on it."""
    return [dict(r) for r in ctx.conn.execute(select(ot.purchase_order_line).where(
        ot.purchase_order_line.c.company_id == ctx.company_id,
        ot.purchase_order_line.c.order_id == order_id
    ).order_by(ot.purchase_order_line.c.line_no)).mappings()]


def line_of(ctx: Ctx, order: dict, item_said: str, line: int | None = None) -> dict:
    """The order's line for the item the owner named, or the numbered one of
    that item's lines. Two lines of one item and no number asks, with the line
    numbers as choices."""
    item = masters.find_item(ctx, item_said)
    lines = order_lines(ctx, order["id"])
    on = [ln for ln in lines if ln["item_id"] == item["id"]]
    if line is not None:
        numbered = [ln for ln in lines if ln["line_no"] == line]
        if not numbered:
            raise Refusal(f"{order['number']} has no line {line}.", "line_unknown")
        if numbered[0]["item_id"] != item["id"]:
            raise Refusal(f"Line {line} of {order['number']} is not {item['name']}.", "line_unknown")
        return numbered[0]
    if not on:
        raise Refusal(f"{order['number']} has no {item['name']} on it.", "item_not_on_order")
    if len(on) == 1:
        return on[0]
    labels = [f"line {ln['line_no']}: {fmt_qty(to_decimal(ln['quantity']))} x {item['name']} @ "
              f"{fmt_rate(to_decimal(ln['rate']), ctx.currency)}" for ln in on]
    raise Refusal(f"{item['name']} is on {len(on)} lines of {order['number']}: {'; '.join(labels)}. "
                  "Which line?", "line_ambiguous", options=labels, field="line",
                  choices=[{"label": lb, "ref": ln["line_no"]} for lb, ln in zip(labels, on)])


def net_rate(order_line: dict) -> Decimal:
    """One order line's net rate: its amount over its quantity, to four places.

    A receipt values its lines at this rate, and a bill line takes it as its
    default rate. Money made from it is quantized by the caller."""
    with localcontext() as context:
        context.prec = 60
        rate = to_decimal(order_line["amount"]) / to_decimal(order_line["quantity"])
    return rate.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def receipt_line_totals(ctx: Ctx, receipt_line_id: str) -> dict:
    """One receipt line's sums from its rows: accepted, returned, billed and
    rest (accepted less returned less billed), the rate and the money value.

    Returned counts every return line; billed counts the bill lines whose bill
    is not cancelled, drafts included. The rate is the value over accepted, to
    four places; with nothing accepted it is the order line's net rate."""
    line = ctx.conn.execute(select(ot.purchase_receipt_line).where(
        ot.purchase_receipt_line.c.company_id == ctx.company_id,
        ot.purchase_receipt_line.c.id == receipt_line_id)).mappings().first()
    if line is None:
        raise Refusal("That receipt line does not exist in this company.", "receipt_unknown")
    line = dict(line)
    accepted = to_decimal(line["accepted"])
    value = to_decimal(line["amount"])
    returned = sum((to_decimal(r["quantity"]) for r in ctx.conn.execute(
        select(ot.purchase_return_line.c.quantity).where(
            ot.purchase_return_line.c.company_id == ctx.company_id,
            ot.purchase_return_line.c.receipt_line_id == receipt_line_id)).mappings()), ZERO)
    billed = sum((to_decimal(r["quantity"]) for r in ctx.conn.execute(
        select(purchase_bill_line.c.quantity).join(
            purchase_bill, (purchase_bill.c.company_id == purchase_bill_line.c.company_id)
            & (purchase_bill.c.id == purchase_bill_line.c.bill_id)).where(
            purchase_bill_line.c.company_id == ctx.company_id,
            purchase_bill_line.c.receipt_line_id == receipt_line_id,
            purchase_bill.c.status != "cancelled")).mappings()
        if r["quantity"] is not None), ZERO)
    if accepted > 0:
        with localcontext() as context:
            context.prec = 60
            rate = (value / accepted).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    else:
        order_line = ctx.conn.execute(select(ot.purchase_order_line).where(
            ot.purchase_order_line.c.company_id == ctx.company_id,
            ot.purchase_order_line.c.id == line["order_line_id"])).mappings().first()
        if order_line is None:
            raise Refusal("That order line does not exist in this company.", "order_unknown")
        rate = net_rate(dict(order_line))
    return {"accepted": accepted, "returned": returned, "billed": billed,
            "rest": accepted - returned - billed, "rate": rate, "value": value}


def _items_by_id(ctx: Ctx, ids) -> dict[str, dict]:
    ids = list(ids)
    if not ids:
        return {}
    return {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(ids))).mappings()}


def _tax_shares(ctx: Ctx, picked: list[dict], doc_key: str, voucher: str) -> dict[str, Decimal]:
    """The tax on top that each picked line of a bill or a supplier credit carries, from the stored tax rows of its
    own line (a tax in the price is inside the line's amount and adds nothing). A credit stores its rows below zero,
    so they are turned round to count with the line's amount. When the Tax app is not loaded at all no document
    holds tax, and nothing is added."""
    out: dict[str, Decimal] = {}
    ids = sorted({row[doc_key] for row in picked})
    if not ids:
        return out
    try:
        rows = call_service(ctx, "purchases", "tax.stored_lines_batch", {"vouchers": [
            {"voucher_type": voucher, "voucher_id": i} for i in ids]})["rows"]
    except Refusal:
        return out
    sign = -1 if voucher != "supplier_bill" else 1
    held: dict[tuple[str, int], Decimal] = {}
    for row in rows:
        if row["kind"] == "tax" and not row["price_included"] and row["voucher_type"] == voucher:
            key = (row["voucher_id"], row["line_no"])
            held[key] = held.get(key, ZERO) + sign * to_decimal(row["amount"])
    for row in picked:
        tax = held.get((row[doc_key], row["line_no"]), ZERO)
        if tax != 0:
            out[row["id"]] = tax
    return out


def line_progress(ctx: Ctx, order_id: str) -> list[dict]:
    """Each line's progress from the rows only, in line order: ordered,
    received (accepted on receipts not cancelled, less returned), rejected,
    returned, billed (the quantities of goods lines of submitted bills not
    cancelled, less credited), credited, still due, to bill, the received,
    billed and credited values, cleared (with the line's closing rows), the 2300
    rest, and the line total.
    A service line has no receipt leg: its received and rest stay 0."""
    lines = order_lines(ctx, order_id)
    items = _items_by_id(ctx, {ln["item_id"] for ln in lines})
    line_ids = [ln["id"] for ln in lines]
    receipts = [dict(r) for r in ctx.conn.execute(select(ot.purchase_receipt).where(
        ot.purchase_receipt.c.company_id == ctx.company_id,
        ot.purchase_receipt.c.order_id == order_id)).mappings()]
    open_ids = [r["id"] for r in receipts if r["status"] != "cancelled"]
    rlines: list[dict] = []
    if open_ids:
        rlines = [dict(r) for r in ctx.conn.execute(select(ot.purchase_receipt_line).where(
            ot.purchase_receipt_line.c.company_id == ctx.company_id,
            ot.purchase_receipt_line.c.receipt_id.in_(open_ids))).mappings()]
    rline_ids = [r["id"] for r in rlines]
    returns: list[dict] = []
    if rline_ids:
        returns = [dict(r) for r in ctx.conn.execute(select(ot.purchase_return_line).where(
            ot.purchase_return_line.c.company_id == ctx.company_id,
            ot.purchase_return_line.c.receipt_line_id.in_(rline_ids))).mappings()]
    blines: list[dict] = []
    if line_ids:
        blines = [dict(r) for r in ctx.conn.execute(
            select(purchase_bill_line).join(
                purchase_bill, (purchase_bill.c.company_id == purchase_bill_line.c.company_id)
                & (purchase_bill.c.id == purchase_bill_line.c.bill_id)).where(
                purchase_bill_line.c.company_id == ctx.company_id,
                purchase_bill_line.c.order_line_id.in_(line_ids),
                purchase_bill.c.status == "submitted")).mappings()]
    bline_ids = [b["id"] for b in blines]
    credits: list[dict] = []
    if bline_ids:
        credits = [dict(r) for r in ctx.conn.execute(select(ot.supplier_credit_line).where(
            ot.supplier_credit_line.c.company_id == ctx.company_id,
            ot.supplier_credit_line.c.bill_line_id.in_(bline_ids))).mappings()]
    bill_tax = _tax_shares(ctx, blines, "bill_id", "supplier_bill") if blines else {}
    credit_tax = (_tax_shares(ctx, credits, "credit_id", "supplier_credit")
                  if credits else {})
    by_order_line: dict[str, dict] = {ln["id"]: {
        "accepted": ZERO, "rejected": ZERO, "returned": ZERO, "receipt_value": ZERO, "return_value": ZERO,
        "billed_qty": ZERO, "billed_value": ZERO, "cleared": ZERO, "billed_tax": ZERO, "credited_tax": ZERO,
        "credited_qty": ZERO, "credited_value": ZERO, "clearing": ZERO} for ln in lines}
    rline_order = {r["id"]: r["order_line_id"] for r in rlines}
    for r in rlines:
        slot = by_order_line[r["order_line_id"]]
        slot["accepted"] += to_decimal(r["accepted"])
        slot["rejected"] += to_decimal(r["rejected"] or 0)
        slot["receipt_value"] += to_decimal(r["amount"])
    for r in returns:
        slot = by_order_line.get(rline_order.get(r["receipt_line_id"], ""))
        if slot is None:
            continue
        slot["returned"] += to_decimal(r["quantity"])
        slot["return_value"] += to_decimal(r["value"])
    bline_order = {b["id"]: b["order_line_id"] for b in blines}
    for b in blines:
        slot = by_order_line[b["order_line_id"]]
        slot["billed_qty"] += to_decimal(b["quantity"])
        slot["billed_value"] += to_decimal(b["amount"])
        slot["billed_tax"] += bill_tax.get(b["id"], ZERO)
        if b["cleared"] is not None:
            slot["cleared"] += to_decimal(b["cleared"])
    for c in credits:
        slot = by_order_line.get(bline_order.get(c["bill_line_id"], ""))
        if slot is None:
            continue
        slot["credited_qty"] += to_decimal(c["quantity"])
        slot["credited_value"] += to_decimal(c["amount"])
        slot["credited_tax"] += credit_tax.get(c["id"], ZERO)
        if c["clearing"] is not None:
            slot["clearing"] += to_decimal(c["clearing"])
    if line_ids:
        settle = ot.purchase_line_settlement
        for order_line_id, amount in ctx.conn.execute(select(settle.c.order_line_id, settle.c.amount).where(
                settle.c.company_id == ctx.company_id, settle.c.order_line_id.in_(line_ids))).all():
            by_order_line[order_line_id]["cleared"] += to_decimal(amount)
    out = []
    for ln in lines:
        slot = by_order_line[ln["id"]]
        ordered = to_decimal(ln["quantity"])
        stock = items.get(ln["item_id"], {}).get("kind") == "stock"
        received = slot["accepted"] - slot["returned"] if stock else ZERO
        billed = slot["billed_qty"] - slot["credited_qty"]
        received_value = slot["receipt_value"] - slot["return_value"] if stock else ZERO
        cleared = slot["cleared"] - slot["clearing"]
        out.append({
            "line_no": ln["line_no"], "item_id": ln["item_id"],
            "item": items.get(ln["item_id"], {}).get("name", ln["item_id"]),
            "line_total": to_decimal(ln["amount"]), "ordered": ordered, "received": received,
            "rejected": slot["rejected"], "returned": slot["returned"], "billed": billed,
            "credited": slot["credited_qty"],
            "still_due": max(ordered - received, ZERO),
            "to_bill": (received - billed) if stock else (ordered - billed),
            "received_value": received_value, "billed_value": slot["billed_value"],
            "credited_value": slot["credited_value"], "cleared": cleared,
            "billed_tax": slot["billed_tax"], "credited_tax": slot["credited_tax"],
            "rest": received_value - cleared if stock else ZERO})
    return out


def order_figures(ctx: Ctx, order: dict) -> dict:
    """The order's summed progress, its total, and its open value: total less
    billed value plus credited value, each with the tax it carries, as the total does. Pure figures: the status
    plays no part."""
    entries = line_progress(ctx, order["id"])
    total = to_decimal(order["total"])
    billed_value = sum((e["billed_value"] for e in entries), ZERO)
    credited_value = sum((e["credited_value"] for e in entries), ZERO)
    billed_tax = sum((e["billed_tax"] for e in entries), ZERO)
    credited_tax = sum((e["credited_tax"] for e in entries), ZERO)
    return {
        "ordered": sum((e["ordered"] for e in entries), ZERO),
        "received": sum((e["received"] for e in entries), ZERO),
        "rejected": sum((e["rejected"] for e in entries), ZERO),
        "returned": sum((e["returned"] for e in entries), ZERO),
        "billed": sum((e["billed"] for e in entries), ZERO),
        "credited": sum((e["credited"] for e in entries), ZERO),
        "still_due": sum((e["still_due"] for e in entries), ZERO),
        "to_bill": sum((e["to_bill"] for e in entries), ZERO),
        "received_value": sum((e["received_value"] for e in entries), ZERO),
        "billed_value": billed_value,
        "credited_value": credited_value,
        "cleared": sum((e["cleared"] for e in entries), ZERO),
        "rest": sum((e["rest"] for e in entries), ZERO),
        "total": total,
        "open_value": total - (billed_value + billed_tax) + (credited_value + credited_tax)}


def _status_from(ctx: Ctx, order: dict) -> str:
    """The order's status from its rows: a cancelled order and one closed by a
    card stay as they are; otherwise the follow dates give the base, stock
    lines move through received and billed, and service lines only through
    billed. A later return steps an automatic close back: it sets no date."""
    if order["status"] == "cancelled" or order.get("closed_at") is not None:
        return order["status"]
    lines = order_lines(ctx, order["id"])
    items = _items_by_id(ctx, {ln["item_id"] for ln in lines})
    entries = {e["line_no"]: e for e in line_progress(ctx, order["id"])}
    if order.get("confirmed_at") is not None:
        base = "confirmed"
    elif order.get("sent_at") is not None:
        base = "sent"
    else:
        base = "submitted"
    stock = [ln for ln in lines if items.get(ln["item_id"], {}).get("kind") == "stock"]
    if stock:
        if any(entries[ln["line_no"]]["received"] < to_decimal(ln["quantity"]) for ln in stock):
            if any(entries[ln["line_no"]]["received"] > 0 for ln in stock):
                return "partly_received"
            return base
        if all(entries[ln["line_no"]]["billed"] <= 0 for ln in lines):
            return "received"
        if all(entries[ln["line_no"]]["billed"] >= to_decimal(ln["quantity"]) for ln in lines):
            return "closed"
        return "partly_billed"
    if all(entries[ln["line_no"]]["billed"] <= 0 for ln in lines):
        return base
    if all(entries[ln["line_no"]]["billed"] >= to_decimal(ln["quantity"]) for ln in lines):
        return "closed"
    return "partly_billed"


def recompute_status(ctx: Ctx, order: dict) -> str:
    """The order's status from its rows, written only when it changes, in the
    caller's transaction. Returns the status the order holds now."""
    status = _status_from(ctx, order)
    if status != order["status"]:
        ctx.conn.execute(ot.purchase_order.update().where(
            ot.purchase_order.c.id == order["id"]).values(status=status))
    return status
