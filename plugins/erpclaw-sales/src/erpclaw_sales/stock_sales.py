"""The sales documents that move stock: an invoice's stock lines, sales orders and their deliveries, credit notes.

Stock is reached only through the stock plugin's services (`call_service`), and only when the stock plugin is
enabled in these books; sales never reads a stock table. A stock item named while it is not enabled gets the planned
stock reply, and nothing is written. The stock plugin computes every cost: an issue's at its valuation, a return's at
the cost the goods left at. The document's single posting carries the lines it returned, and the stock plugin
compares them before the commit ends.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import dialect, dimensions, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import CARD_WARNING_MAX, Shown
from erpclaw_core.masters import normalise_name
from erpclaw_core.money import fmt, fmt_qty, fmt_rate, quantize, share_of, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import call_service, is_enabled

from . import tables as t
from .service import (AR, SALES, _active_tax_names, _standing_total, customer_name, invoice_lines,
                      invoice_status, line_discounts, next_credit_note_number, note_standing, paid_on,
                      plan_credit_tax, store_tax_lines, written_off_words)

ZERO = Decimal(0)
PLANNED_STOCK = "Selling from stock isn't available yet."

# What this module adds to the manifest: the free-stock service `available` reads; and for a delivery that carries a
# pick list, the bin services that lower the picked bins and the warehouse services that give the picked lines and
# finish the list (the warehouse plugin is optional, so a pick is refused while it is off).
DECLARES = {"uses": ["stock.free_quantity?", "stock.preview_bin_move?", "stock.move_bin_stock?",
                     "warehouse.pick_for_delivery?", "warehouse.finish_pick?"]}

# Goods the old system delivered before the move have no delivery line for an order invoice to cover. When an order
# invoice line bills them, this audit row records it: the row names the invoice line, and its detail the order line
# and the quantity billed. The row counts that quantity as invoiced while its invoice is not cancelled.
PRE_MOVE_BILLED = "bill_pre_move"
# How a refusal names the delivery of goods delivered before the move: it has no number and no row.
PRE_MOVE_DELIVERY = "made before the move"


# ---------------------------------------------------------------- the guard and the stock services

def planned_stock() -> Refusal:
    return Refusal(PLANNED_STOCK, "planned", capability="planned.stock")


def stock_on(ctx: Ctx) -> bool:
    return is_enabled(ctx.conn, "stock")


def is_stock(item: dict) -> bool:
    return item.get("kind") == "stock"


def guard(ctx: Ctx, items) -> None:
    """A stock item takes the stock path only while the stock plugin is enabled here; otherwise the planned reply."""
    if any(is_stock(i) for i in items) and not stock_on(ctx):
        raise planned_stock()


def stock(ctx: Ctx, service: str, **inp) -> dict:
    """One stock service, as the sales plugin; a stock plugin that went away meanwhile is the planned reply."""
    try:
        return call_service(ctx, "sales", f"stock.{service}", inp)
    except Refusal as r:
        if r.code == "plugin_not_enabled":
            raise planned_stock() from None
        raise


def lines_of(out: list[dict]) -> list[ledger.Line]:
    """The ledger lines a stock service returned, as the document's posting carries them."""
    return [ledger.Line(ln["account"], debit=to_decimal(ln["debit"]), credit=to_decimal(ln["credit"])) for ln in out]


def summed(lines: list[ledger.Line]) -> list[ledger.Line]:
    """Lines summed per account, debit or credit by the sign of the net: one line per account, none for a zero."""
    net: dict[str, Decimal] = {}
    for ln in lines:
        net[ln.account_id] = net.get(ln.account_id, ZERO) + ln.debit - ln.credit
    return [ledger.Line(a, debit=v if v > 0 else ZERO, credit=-v if v < 0 else ZERO) for a, v in net.items() if v]


# ---------------------------------------------------------------- the lot, serial, tick and reservation a line names

_FIELD_ORDER = ("lot", "serial", "use_expired_lot", "reservation")

_FIELD_WORDS = {"lot": "a lot number", "serial": "a serial number", "use_expired_lot": "the expired-lot tick",
                "reservation": "a reservation"}


def named_fields(lot: str | None = None, serial: str | None = None, use_expired_lot: bool = False,
                 reservation: str | None = None) -> dict:
    """The pass-through fields a line set, and only those: a text that is not empty, the tick when true."""
    out = {}
    if lot:
        out["lot"] = lot
    if serial:
        out["serial"] = serial
    if use_expired_lot:
        out["use_expired_lot"] = True
    if reservation:
        out["reservation"] = reservation
    return out


def not_named(value: object) -> bool:
    """A pass-through field the line did not set, read as `named_fields` reads it: no text, an empty text, the tick
    false. A line input leaves such a field out of its dump, so the card's fields carry only what was named."""
    return not value


def _first_named(fields: dict) -> str:
    return next(name for name in _FIELD_ORDER if name in fields)


def refuse_non_stock_fields(item: dict, fields: dict, index: int) -> None:
    """A field on a line whose item is not a stock item: `item_not_stock`, naming the line's field. Runs before
    any stock call, so a field on a service line is refused and never silently left out."""
    if fields and not is_stock(item):
        name = _first_named(fields)
        raise Refusal(f"{item['name']} is not a stock item: its line cannot carry {_FIELD_WORDS[name]}.",
                      "item_not_stock", field=f"items.{index}.{name}")


def refuse_unstocked_credit_fields(inv_number: str, line_no: int, ln: dict, fields: dict, index: int) -> None:
    """A field on a credit-note line not sold from stock: `item_not_stock`, naming the line's field."""
    if fields and not sold_from_stock(ln):
        name = _first_named(fields)
        raise Refusal(f"Line {line_no} of {inv_number} was not sold from stock: it cannot carry "
                      f"{_FIELD_WORDS[name]}.", "item_not_stock", field=f"items.{index}.{name}")


# ---------------------------------------------------------------- where a stock line is taken from

@dataclass
class Source:
    warehouse: str
    name: str
    held: Decimal
    why: str | None = None  # why stock chose it when no warehouse was named (its choose_warehouse reason), else None


# The words after "{warehouse}: you did not name a warehouse, " for each reason stock gives for its choice.
WHY_WORDS = {"only_one": "and it is the only one.",
             "item_default": "so the item's own warehouse is used.",
             "company_default": "so the default warehouse of the books is used.",
             "enough": "and it is the only one that holds enough."}


def chosen_words(source: Source, serial: str | None = None) -> str:
    """The filled-in sentence of a warehouse stock chose for a line that named none, with the reason stock gave."""
    if source.why == "serial" and serial:
        reason = f"and {serial.strip()} is there."
    else:
        reason = WHY_WORDS.get(source.why or "only_one", WHY_WORDS["only_one"])
    return f"{source.name}: you did not name a warehouse, {reason}"


def holdings(ctx: Ctx, item: dict) -> list[dict]:
    """Every warehouse of the company with what it holds of the item, in the order they were made."""
    return stock(ctx, "stock_on_hand", item=item["id"])["warehouses"]


def warehouse_choices(whs: list[dict]) -> tuple[list[str], list[dict]]:
    labels = [f"{w['name']} ({fmt_qty(to_decimal(w['qty']))} on hand)" for w in whs]
    return labels, [{"label": lb, "ref": w["name"]} for lb, w in zip(labels, whs)]


def short(item: dict, whs: list[dict], qty: Decimal, needs: str) -> Refusal:
    """Short stock, with what each warehouse holds: nothing moves between warehouses to cover it."""
    held = [w for w in whs if to_decimal(w["qty"]) > 0]
    where = ", ".join(f"{fmt_qty(to_decimal(w['qty']))} on hand in {w['name']}" for w in held) or "none on hand"
    if held and len(held) < len(whs):
        where += ", 0 elsewhere"
    return Refusal(f"{item['name']}: {where}; {needs} needs {fmt_qty(qty)}.", "insufficient_stock")


def named_warehouse(ctx: Ctx, item: dict, said: str) -> dict:
    """The warehouse the owner named, by name among the item's warehouses; another name is the warehouse question."""
    whs = holdings(ctx, item)
    hit = [w for w in whs if normalise_name(w["name"]) == normalise_name(said)]
    if hit:
        return hit[0]
    labels, choices = warehouse_choices(whs)
    raise Refusal(f"There is no warehouse called '{said}'. {item['name']} can come from: {'; '.join(labels)}. "
                  "Which one?", "warehouse_unknown", options=labels, field="warehouse", choices=choices)


def source(ctx: Ctx, item: dict, qty: Decimal, *, said: str | None = None, warehouse_id: str | None = None,
           needs: str = "the invoice", lot: str | None = None, serial: str | None = None) -> Source:
    """A stock line's warehouse: the one named (by the owner's words, or as stored on a draft), else the stock
    plugin's choice, which may ask which one; short stock is refused with each warehouse's figure. The line's lot
    and serial go to the choice with it."""
    whs = holdings(ctx, item)
    if warehouse_id is not None:
        w = next((x for x in whs if x["warehouse"] == warehouse_id), None)
        if w is None:
            raise Refusal(f"The warehouse named for {item['name']} no longer exists.", "warehouse_unknown")
    elif said:
        w = named_warehouse(ctx, item, said)
    else:
        out = stock(ctx, "choose_warehouse", item=item["id"], qty=fmt_qty(qty),
                    **named_fields(lot=lot, serial=serial))
        if "chosen" not in out:
            raise short(item, whs, qty, needs)
        w = next(x for x in whs if x["warehouse"] == out["chosen"]["warehouse"])
        if to_decimal(w["qty"]) < qty:
            raise short(item, whs, qty, needs)
        return Source(w["warehouse"], w["name"], to_decimal(w["qty"]), out["chosen"].get("why"))
    if to_decimal(w["qty"]) < qty:
        raise short(item, whs, qty, needs)
    return Source(w["warehouse"], w["name"], to_decimal(w["qty"]))


# ---------------------------------------------------------------- issues

@dataclass
class Issued:
    """One stock line of a document, as previewed or issued: where from, at what cost, the fields its line named,
    and the stock output's card rows."""
    key: object  # the document line it belongs to
    item: dict
    qty: Decimal
    source: Source
    cost: Decimal
    note: str | None = None
    entry_id: str | None = None
    stock_line: int | None = None
    lot: str | None = None
    serial: str | None = None
    use_expired_lot: bool = False
    reservation: str | None = None
    card_rows: list[dict] | None = None
    from_bins: Decimal | None = None  # the part of qty picked from bins, which the delivery lowers itself


@dataclass
class StockPlan:
    issued: list[Issued] = field(default_factory=list)
    lines: list[ledger.Line] = field(default_factory=list)  # the stock lines the posting carries
    read_set: list[tuple[str, str]] = field(default_factory=list)


def _wanted(issued: list[Issued]) -> list[dict]:
    return [{"item": i.item["id"], "warehouse": i.source.warehouse, "qty": fmt_qty(i.qty),
             **named_fields(lot=i.lot, serial=i.serial, use_expired_lot=i.use_expired_lot,
                            reservation=i.reservation),
             **({"from_bins": fmt_qty(i.from_bins)} if i.from_bins else {})} for i in issued]


def preview_issue(ctx: Ctx, voucher_type: str, posting_date: date, wanted: list[Issued]) -> StockPlan:
    if not wanted:
        return StockPlan()
    out = stock(ctx, "preview_issue", voucher_type=voucher_type, voucher="preview",
                posting_date=posting_date.isoformat(), lines=_wanted(wanted))
    for i, c in zip(wanted, out["lines"]):
        i.cost, i.note = to_decimal(c["cost"]), c.get("card_note")
        i.card_rows = c.get("card_rows")
    return StockPlan(wanted, lines_of(out["ledger_lines"]), [tuple(r) for r in out["read_set"]])


def issue(ctx: Ctx, voucher_type: str, voucher_id: str, posting_date: date, wanted: list[Issued]) -> StockPlan:
    """Issue the lines on the voucher, inside the approved commit: a voucher's stock lines are numbered from 1."""
    if not wanted:
        return StockPlan()
    out = stock(ctx, "issue", voucher_type=voucher_type, voucher=voucher_id, posting_date=posting_date.isoformat(),
                lines=_wanted(wanted))
    for n, (i, c, eid) in enumerate(zip(wanted, out["lines"], out["entry_ids"]), 1):
        i.cost, i.note, i.entry_id, i.stock_line = to_decimal(c["cost"]), c.get("card_note"), eid, n
        i.card_rows = c.get("card_rows")
    return StockPlan(wanted, lines_of(out["ledger_lines"]))


# ---------------------------------------------------------------- an invoice's stock lines

def items_by_id(ctx: Ctx, ids) -> dict[str, dict]:
    return {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(list(ids)))).mappings()}


def covered_lines(ctx: Ctx, line_ids: list[str]) -> set[str]:
    """The invoice lines made from an order's deliveries or from goods delivered before the move: their stock left
    with the delivery, or from the old system's stock."""
    if not line_ids:
        return set()
    covered = set(ctx.conn.execute(select(t.invoice_delivery.c.invoice_line_id).where(
        t.invoice_delivery.c.company_id == ctx.company_id,
        t.invoice_delivery.c.invoice_line_id.in_(line_ids))).scalars())
    return covered | {line_id for line_id, _, _ in _pre_move_bills(ctx, invoice_line_ids=line_ids)}


def _pre_move_bills(ctx: Ctx, *, invoice_line_ids: list[str] | None = None,
                    order_line_ids: list[str] | None = None) -> list[tuple[str, str, Decimal]]:
    """The recorded bills of goods delivered before the move, of those invoice lines or those order lines: each
    as (invoice line, order line, quantity)."""
    a = m.audit_log
    q = select(a.c.document_id, a.c.detail).where(
        a.c.company_id == ctx.company_id, a.c.action == PRE_MOVE_BILLED, a.c.document_type == "sales_invoice_line")
    if invoice_line_ids is not None:
        q = q.where(a.c.document_id.in_(invoice_line_ids))
    if order_line_ids is not None:
        q = q.where(dialect.json_text_in(ctx, a.c.detail, "order_line", order_line_ids))
    out = []
    for r in ctx.conn.execute(q.order_by(a.c.at, a.c.id)):
        detail = json.loads(r.detail)
        out.append((r.document_id, detail["order_line"], to_decimal(detail["quantity"])))
    return out


def draft_issues(ctx: Ctx, lines: list[dict], line_fields: dict[str, dict] | None = None) -> list[Issued]:
    """A draft's stock lines at its submission, each from its named warehouse or the one chosen now. A line written
    while its item was a service is refused with the planned reply: it is never submitted without its movement.
    A line with no item moves no stock and is skipped. `line_fields` holds, by line id, the lot, serial,
    expired-lot tick and reservation a line named (as `named_fields` gives them): the line's warehouse is chosen
    with its lot and serial, and its issue carries every field, as the card of an invoice created and submitted at
    once showed them. A stored draft keeps no such field, so its submission names none."""
    items = items_by_id(ctx, {ln["item_id"] for ln in lines if ln["item_id"] is not None})
    covered = covered_lines(ctx, [ln["id"] for ln in lines])
    stocked = [ln for ln in lines
               if ln["item_id"] is not None and is_stock(items[ln["item_id"]]) and ln["id"] not in covered]
    if not stocked:
        return []
    if any(ln["item_kind"] != "stock" for ln in stocked) or not stock_on(ctx):
        raise planned_stock()
    out = []
    for ln in stocked:
        item, qty, fields = items[ln["item_id"]], to_decimal(ln["quantity"]), (line_fields or {}).get(ln["id"], {})
        out.append(Issued(ln["id"], item, qty, source(ctx, item, qty, warehouse_id=ln["named_warehouse_id"],
                                                      lot=fields.get("lot"), serial=fields.get("serial")),
                          ZERO, **fields))
    return out


def record_issues(ctx: Ctx, plan: StockPlan) -> None:
    for i in plan.issued:
        ctx.conn.execute(t.invoice_issue.insert().values(
            id=new_id(), company_id=ctx.company_id, invoice_line_id=i.key, currency=ctx.currency,
            warehouse_id=i.source.warehouse, quantity=i.qty, cost=quantize(i.cost, ctx.currency),
            stock_entry_id=i.entry_id, stock_line=i.stock_line))


def preview_invoice_reversal(ctx: Ctx, invoice_id: str, when: date) -> dict:
    """Only this invoice's own issues select the stock branch; deliveries keep their stock."""
    line_ids = [ln["id"] for ln in invoice_lines(ctx, invoice_id)]
    issues = ctx.conn.execute(select(t.invoice_issue).where(
        t.invoice_issue.c.company_id == ctx.company_id,
        t.invoice_issue.c.invoice_line_id.in_(line_ids))).mappings().all()
    deliveries = ctx.conn.execute(select(t.invoice_delivery.c.id, t.delivery_line.c.stock_entry_id).join(
        t.delivery_line, t.delivery_line.c.id == t.invoice_delivery.c.delivery_line_id).where(
        t.invoice_delivery.c.company_id == ctx.company_id,
        t.invoice_delivery.c.invoice_line_id.in_(line_ids))).mappings().all()
    rows = [(t.invoice_issue.name, r["id"]) for r in issues]
    rows += [(t.invoice_delivery.name, r["id"]) for r in deliveries]
    if not issues:
        return {"mirror_entries": [], "read_set": rows,
                "delivery_backed": any(r["stock_entry_id"] for r in deliveries)}
    if not stock_on(ctx):
        raise planned_stock()
    out = stock(ctx, "preview_reverse", original={"voucher_type": "sales_invoice", "voucher": invoice_id},
                reversal_date=when.isoformat())
    return {**out, "read_set": [*rows, *(tuple(r) for r in out["read_set"])],
            "delivery_backed": any(r["stock_entry_id"] for r in deliveries)}


# ---------------------------------------------------------------- sales orders

def find_order(ctx: Ctx, said: str) -> dict:
    s = said.strip().upper()
    rows = [dict(r) for r in ctx.conn.execute(select(t.order).where(t.order.c.company_id == ctx.company_id)).mappings()]
    exact = [r for r in rows if r["number"].upper() == s]
    if exact:
        return exact[0]
    # the number it had in earlier books, before the last digits
    earlier = [r for r in rows if (r.get("import_ref") or "").strip().upper() == s]
    if len(earlier) == 1:
        return earlier[0]
    if earlier:
        names = {r["id"]: customer_name(ctx, r["customer_id"]) for r in earlier}
        labels = [f"{r['number']} (old {r['import_ref']}, {names[r['id']]})" for r in earlier]
        raise Refusal(f"More than one sales order has the old number '{said}': {'; '.join(labels)}. Which one?",
                      "order_unknown", options=labels, field="order",
                      choices=[{"label": lb, "ref": {"order": r["number"]}} for lb, r in zip(labels, earlier)])
    tail = [r for r in rows if s.isdigit() and r["number"].endswith(f"-{int(s):05d}")]
    if len(tail) == 1:
        return tail[0]
    raise Refusal(f"I can't find sales order '{said}'.", "order_unknown")


def order_lines(ctx: Ctx, order_id: str) -> list[dict]:
    """The order's live lines: the lines of its live revision, by line number. Old revisions stay for history."""
    revision = ctx.conn.execute(select(t.order.c.revision).where(
        t.order.c.company_id == ctx.company_id, t.order.c.id == order_id)).scalar_one_or_none()
    q = select(t.order_line).where(
        t.order_line.c.company_id == ctx.company_id, t.order_line.c.order_id == order_id)
    if revision is not None:
        q = q.where(t.order_line.c.revision == revision)
    return [dict(r) for r in ctx.conn.execute(q.order_by(t.order_line.c.line_no)).mappings()]


def available(ctx: Ctx, item: dict) -> Decimal:
    """The item's free stock over every warehouse, through stock's free figure; no reservation logic of its own."""
    out = stock(ctx, "free_quantity", item=item["id"])
    return sum((to_decimal(w["free"]) for w in out["warehouses"]), ZERO)


def order_net(lines: list[dict]) -> Decimal:
    """The order's net: its lines' amounts, each at the item's rate (an order line carries no rate of its own)."""
    return sum((to_decimal(ln["amount"]) for ln in lines), ZERO)


def listed_flag(price_list: str | None) -> str:
    """What an order or quote line keeps of where its rate came from: "yes" when the customer's price list gave it,
    "no" when it was said or is the item's own. The invoice of the order or the quote reads it to choose the tax."""
    return "no" if price_list is None else "yes"


def create_order(ctx: Ctx, customer: dict, priced: list, total: Decimal, delivery_date: date,
                 operation_key: str | None, discount_percent: Decimal | None = None,
                 discount_amount: Decimal | None = None, ship_to_address_id: str | None = None,
                 import_ref: str | None = None, pre_move: list[Decimal] | None = None) -> dict:
    """The order for the full quantity asked, whatever is on hand: it posts nothing, moves and reserves nothing.
    The creation discount and the ship-to row are stored as given; the lines are written at revision 1.

    An order brought from the old system keeps its old number (`import_ref`) and, per line in line order, the
    quantity the old system delivered before the move (`pre_move`). That quantity moves no stock and posts
    nothing; the one delivered rule counts it, so the order starts with the status it gives."""
    oid = new_id()
    number = next_number(ctx, "SO", ctx.today)
    ctx.conn.execute(t.order.insert().values(
        id=oid, company_id=ctx.company_id, number=number, customer_id=customer["id"], posting_date=ctx.today,
        delivery_date=delivery_date, currency=ctx.currency, total=total, status="submitted",
        operation_key=operation_key, created_at=now(), discount_percent=discount_percent,
        discount_amount=discount_amount, ship_to_address_id=ship_to_address_id, import_ref=import_ref))
    before = list(pre_move) if pre_move is not None else [ZERO] * len(priced)
    for n, (p, q) in enumerate(zip(priced, before, strict=True), 1):
        ctx.conn.execute(t.order_line.insert().values(
            id=new_id(), company_id=ctx.company_id, order_id=oid, currency=ctx.currency, line_no=n,
            item_id=p.item["id"], quantity=p.quantity, rate=p.rate, amount=p.amount, delivered_before_move=q,
            listed=listed_flag(p.price_list)))
    status = "submitted"
    if any(q > 0 for q in before):
        status = set_order_status(ctx, {"id": oid, "status": status})
    if import_ref is None:
        audit(ctx, "create_sales_order", "sales_order", oid, detail={"number": number, "total": str(total)})
    else:
        audit(ctx, "import_sales_order", "sales_order", oid,
              detail={"number": number, "total": str(total), "import_ref": import_ref})
    return {"id": oid, "number": number, "status": status}


def _delivery_lines(ctx: Ctx, order_line_ids: list[str]) -> list[dict]:
    """The delivery lines of those order lines, oldest delivery first, with their delivery's number and date."""
    if not order_line_ids:
        return []
    d, dl = t.delivery, t.delivery_line
    return [dict(r) for r in ctx.conn.execute(
        select(dl, d.c.number.label("delivery_number"), d.c.posting_date.label("delivery_date")).join(
            d, (d.c.company_id == dl.c.company_id) & (d.c.id == dl.c.delivery_id)).where(
            dl.c.company_id == ctx.company_id, dl.c.order_line_id.in_(order_line_ids)).order_by(
            d.c.posting_date, d.c.number, dl.c.id)).mappings()]


def _invoiced(ctx: Ctx, delivery_line_ids: list[str]) -> dict[str, Decimal]:
    """Per delivery line, the quantity order invoices still bill: the rows of a cancelled invoice bill nothing, so
    after a cancel the order can be invoiced again for those goods (an order invoice is never a draft)."""
    if not delivery_line_ids:
        return {}
    idl, il, inv = t.invoice_delivery, t.invoice_line, t.invoice
    rows = ctx.conn.execute(select(idl.c.delivery_line_id, idl.c.quantity).join(
        il, (il.c.company_id == idl.c.company_id) & (il.c.id == idl.c.invoice_line_id)).join(
        inv, (inv.c.company_id == il.c.company_id) & (inv.c.id == il.c.invoice_id)).where(
        idl.c.company_id == ctx.company_id,
        idl.c.delivery_line_id.in_(delivery_line_ids),
        inv.c.status != "cancelled")).all()
    out: dict[str, Decimal] = {}
    for r in rows:
        out[r.delivery_line_id] = out.get(r.delivery_line_id, ZERO) + to_decimal(r.quantity)
    return out


def _delivery_returned(ctx: Ctx, delivery_line_ids: list[str]) -> dict[str, Decimal]:
    """Per delivery line, the quantity sales returns have taken back: every return line counts, since a return
    is never cancelled or deleted."""
    if not delivery_line_ids:
        return {}
    rows = ctx.conn.execute(select(t.return_line.c.delivery_line_id, t.return_line.c.qty).where(
        t.return_line.c.company_id == ctx.company_id,
        t.return_line.c.delivery_line_id.in_(delivery_line_ids))).all()
    out: dict[str, Decimal] = {}
    for r in rows:
        out[r.delivery_line_id] = out.get(r.delivery_line_id, ZERO) + to_decimal(r.qty)
    return out


@dataclass
class OrderState:
    lines: list[dict]
    delivered: dict[str, Decimal]  # per order line, net of returns, with what was delivered before the move
    invoiced: dict[str, Decimal]   # per order line
    deliveries: list[dict]         # every delivery line, oldest first
    invoiced_of: dict[str, Decimal]  # per delivery line
    returned_of: dict[str, Decimal]  # per delivery line
    pre_move: dict[str, Decimal] = field(default_factory=dict)  # per order line, delivered before the move
    pre_move_invoiced: dict[str, Decimal] = field(default_factory=dict)  # per order line, of the pre-move quantity

    def uninvoiced(self, d: dict) -> Decimal:
        """A delivery line's quantity still to invoice: its quantity less what invoices bill and what sales
        returns took back."""
        return to_decimal(d["quantity"]) - self.invoiced_of.get(d["id"], ZERO) - self.returned_of.get(d["id"], ZERO)

    def pre_move_uninvoiced(self, line_id: str) -> Decimal:
        """An order line's quantity delivered before the move and not yet invoiced."""
        return self.pre_move.get(line_id, ZERO) - self.pre_move_invoiced.get(line_id, ZERO)


def _pre_move_invoiced(ctx: Ctx, order_line_ids: list[str]) -> dict[str, Decimal]:
    """Per order line, the quantity delivered before the move that live order invoices bill: the bills of a
    cancelled invoice bill nothing."""
    if not order_line_ids:
        return {}
    bills = _pre_move_bills(ctx, order_line_ids=order_line_ids)
    if not bills:
        return {}
    il, inv = t.invoice_line, t.invoice
    live = set(ctx.conn.execute(select(il.c.id).join(
        inv, (inv.c.company_id == il.c.company_id) & (inv.c.id == il.c.invoice_id)).where(
        il.c.company_id == ctx.company_id, il.c.id.in_([b[0] for b in bills]),
        inv.c.status != "cancelled")).scalars())
    out: dict[str, Decimal] = {}
    for line_id, order_line_id, qty in bills:
        if line_id in live:
            out[order_line_id] = out.get(order_line_id, ZERO) + qty
    return out


def order_state(ctx: Ctx, order: dict) -> OrderState:
    """The one delivered rule: each line's quantity delivered before the move counts as delivered, with no delivery
    line, no stock move and no posting; then each delivery line counts its quantity less what sales returns took
    back, so a return steps the order's delivered quantities and its status back with no change elsewhere. The
    pre-move quantity counts as invoiced as live order invoices bill it."""
    lines = order_lines(ctx, order["id"])
    dls = _delivery_lines(ctx, [ln["id"] for ln in lines])
    ids = [d["id"] for d in dls]
    inv = _invoiced(ctx, ids)
    ret = _delivery_returned(ctx, ids)
    pre = {ln["id"]: to_decimal(ln.get("delivered_before_move") or ZERO) for ln in lines}
    pre_inv = _pre_move_invoiced(ctx, [k for k, q in pre.items() if q > 0])
    delivered = dict(pre)
    invoiced = {ln["id"]: pre_inv.get(ln["id"], ZERO) for ln in lines}
    for d in dls:
        delivered[d["order_line_id"]] += to_decimal(d["quantity"]) - ret.get(d["id"], ZERO)
        invoiced[d["order_line_id"]] += inv.get(d["id"], ZERO)
    return OrderState(lines, delivered, invoiced, dls, inv, ret, pre, pre_inv)


def order_status(state: OrderState) -> str:
    qty = {ln["id"]: to_decimal(ln["quantity"]) for ln in state.lines}
    if all(state.delivered[k] >= q and state.invoiced[k] >= q for k, q in qty.items()):
        return "completed"
    if all(state.delivered[k] >= q for k, q in qty.items()):
        return "delivered"
    return "partly_delivered" if any(v > 0 for v in state.delivered.values()) else "submitted"


def set_order_status(ctx: Ctx, order: dict) -> str:
    """The order's status from its rows, written only when it moves (forward, back to delivered when an invoice
    of the order is cancelled in the same commit, or back a step when a return of the order is written in the
    same commit, by the database's rule). A cancelled order stays as it is: nothing delivered or invoiced can
    move it again."""
    if order["status"] == "cancelled":
        return "cancelled"
    status = order_status(order_state(ctx, order))
    if status != order["status"]:
        ctx.conn.execute(t.order.update().where(t.order.c.id == order["id"]).values(status=status))
    return status


def lock_order(ctx: Ctx, order_id: str) -> dict:
    row = ctx.conn.execute(ledger.for_update(ctx, select(t.order).where(
        t.order.c.company_id == ctx.company_id, t.order.c.id == order_id))).mappings().first()
    if row is None:
        raise Refusal("That sales order does not exist in this company.", "order_unknown")
    return dict(row)


def refuse_if_cancelled(order: dict) -> None:
    """A cancelled order is never delivered or invoiced: the refusal names it."""
    if order["status"] == "cancelled":
        raise Refusal(f"{order['number']} is cancelled; nothing on it can be delivered or invoiced.",
                      "order_cancelled")


def first_delivery(ctx: Ctx, order_id: str) -> dict | None:
    """The order's first delivery, oldest first, or None when nothing on it counts as delivered by the one
    delivered rule: no delivery and nothing delivered before the move, or every delivered quantity returned. Goods
    delivered before the move come first; that delivery has no row, so it answers no id and names itself as
    `PRE_MOVE_DELIVERY`."""
    order = ctx.conn.execute(select(t.order).where(
        t.order.c.company_id == ctx.company_id, t.order.c.id == order_id)).mappings().one()
    state = order_state(ctx, dict(order))
    if not any(q > 0 for q in state.delivered.values()):
        return None
    if any(q > 0 for q in state.pre_move.values()):
        return {"id": None, "number": PRE_MOVE_DELIVERY}
    return dict(ctx.conn.execute(select(t.delivery).where(
        t.delivery.c.company_id == ctx.company_id, t.delivery.c.order_id == order_id
    ).order_by(t.delivery.c.posting_date, t.delivery.c.number, t.delivery.c.id)).mappings().first())


@dataclass
class BilledSoFar:
    """What the order's earlier live invoices bill: their net, their discount, and their ids oldest first. The
    invoices, not cancelled, that bill a delivery line of the order (through `sales_invoice_delivery`, as
    `_invoiced` reads them); their net is the sum of their lines' amounts, their discount their
    `discount_amount`. A cancelled invoice frees its share as it frees its quantities."""
    net: Decimal
    discount: Decimal
    invoices: list[str]


def order_billed_so_far(ctx: Ctx, order: dict) -> BilledSoFar:
    """The order's earlier live invoices, oldest first, with the net and the discount they bill."""
    lines = order_lines(ctx, order["id"])
    dl_ids = [dl["id"] for dl in _delivery_lines(ctx, [ln["id"] for ln in lines])]
    if not dl_ids:
        return BilledSoFar(ZERO, ZERO, [])
    idl, il, inv = t.invoice_delivery, t.invoice_line, t.invoice
    rows = ctx.conn.execute(select(inv.c.id, inv.c.number, inv.c.discount_amount).select_from(idl).join(
        il, (il.c.company_id == idl.c.company_id) & (il.c.id == idl.c.invoice_line_id)).join(
        inv, (inv.c.company_id == il.c.company_id) & (inv.c.id == il.c.invoice_id)).where(
        idl.c.company_id == ctx.company_id, idl.c.delivery_line_id.in_(dl_ids),
        inv.c.status != "cancelled").distinct().order_by(inv.c.number)).mappings().all()
    seen: dict[str, tuple[str, Decimal | None]] = {}
    for r in rows:
        seen.setdefault(r["id"], (r["number"], r["discount_amount"]))
    net, discount, ids = ZERO, ZERO, []
    for iid, (_, damt) in sorted(seen.items(), key=lambda kv: kv[1][0]):
        ids.append(iid)
        net += sum((to_decimal(ln["amount"]) for ln in invoice_lines(ctx, iid)), ZERO)
        discount += to_decimal(damt) if damt is not None else ZERO
    return BilledSoFar(net, discount, ids)


def order_discount(order: dict, lines: list[dict]) -> Decimal:
    """The order's discount money: the order's net less its stored total (the total is the net less the discount
    given at creation). Zero when the order carries no discount."""
    return order_net(lines) - to_decimal(order["total"])


def order_invoice_discount(ctx: Ctx, order: dict, percent, amount,
                           this_net: Decimal) -> tuple[Decimal | None, Decimal | None, Decimal]:
    """The order branch's creation discount: (percent stored or null, money off or null, total). One function for
    the invoice plan and for the write under the order's lock, so both compute the share from the same rows.

    An order with no discount takes today's creation-path rule, so its invoice may state a discount. An order
    with a discount refuses an invoice that states its own (`order_has_discount`); else the invoice takes its
    share of the order's discount: the discount billed so far (the order's money x the net billed so far / the
    order's net, rounded half up at the currency's scale) less the discount of the order's earlier live invoices.
    The net billed so far is the earlier live invoices' net plus this invoice's net. The last invoice of the
    order takes the rest, so the sum is exact. The share is stored as a fixed amount with no percent; a share of
    nothing stores none. A share that would reach this invoice's net is refused."""
    from . import discounts as discounts

    full = order_net(order_lines(ctx, order["id"]))
    money = full - to_decimal(order["total"])
    if money <= 0:
        return discounts.creation_discount(ctx, this_net, percent, amount)
    if percent is not None or amount is not None:
        raise Refusal(f"{order['number']} has {fmt(money, ctx.currency)} off already; an invoice for it takes its "
                      "share of that discount and states none.", "order_has_discount")
    billed = order_billed_so_far(ctx, order)
    net = to_decimal(this_net)
    share = share_of(money, billed.net + net, full, billed.discount, ctx.currency)
    if share >= net:
        raise Refusal(f"The discount ({fmt(share, ctx.currency)} {ctx.currency}) must be less than the net "
                      f"({fmt(net, ctx.currency)} {ctx.currency}).", "discount_exceeds_total")
    if share <= 0:
        return None, None, net
    return None, share, net - share


# ---------------------------------------------------------------- deliveries

@dataclass
class PickedDelivery:
    """The confirmed pick list a delivery carries: its id, number and warehouse; where each part of the delivery was
    picked (bin, lot, serial and quantity), for the card and for the bins each part's entry leaves; each bin the
    delivery lowers, with the quantity; and the rows its card binds (the pick and its lines, and each bin's
    stock)."""
    pick: str
    number: str
    warehouse: str
    warehouse_name: str
    places: dict[int, list[dict]]
    bins: list[tuple[str, str, Decimal]]  # (item, bin, quantity)
    read_set: list[tuple[str, str]]


@dataclass
class DeliveryPlan:
    order: dict
    when: date
    lines: list[tuple[dict, dict, Decimal]]  # (order line, item, quantity delivered now), one per part asked
    stock: StockPlan  # its issues keyed by the part's place in `lines`: one order line may ship from two warehouses
    pick: PickedDelivery | None = None
    left: list[Decimal] = field(default_factory=list)  # for each line asked, what its order line had left before it
    # for each line asked, what all the open order lines of the item ordered and had left before it, together
    together: list[tuple[Decimal, Decimal]] = field(default_factory=list)


def _open_for_delivery(ctx: Ctx, order: dict, when: date) -> OrderState:
    """A cancelled order ships nothing, and no delivery is dated in the future; the order's state."""
    refuse_if_cancelled(order)
    if when > ctx.today:
        raise Refusal("A delivery can't be dated in the future.", "future_date")
    return order_state(ctx, order)


def plan_delivery(ctx: Ctx, order: dict, asked: list[tuple[dict, Decimal, str | None, dict]] | None,
                  when: date) -> DeliveryPlan:
    """What a delivery ships: each line asked, or by default what is left of every line; never more than is left.
    Each asked line carries the fields it named, or none, and the plan keeps what its order line had left before it.
    A cancelled order ships nothing."""
    state = _open_for_delivery(ctx, order, when)
    items = items_by_id(ctx, {ln["item_id"] for ln in state.lines})
    left = {ln["id"]: to_decimal(ln["quantity"]) - state.delivered[ln["id"]] for ln in state.lines}
    picked: list[tuple[dict, dict, Decimal, str | None, dict]] = []
    before: list[Decimal] = []
    together: list[tuple[Decimal, Decimal]] = []
    if asked is None:
        picked = [(ln, items[ln["item_id"]], left[ln["id"]], None, {}) for ln in state.lines if left[ln["id"]] > 0]
    else:
        for k, (item, qty, said, fields) in enumerate(asked):
            on = [ln for ln in state.lines if ln["item_id"] == item["id"]]
            if not on:
                raise Refusal(f"{order['number']} has no {item['name']} on it.", "item_not_on_order")
            ln = next((x for x in on if left[x["id"]] > 0), on[0])
            refuse_non_stock_fields(item, fields, k)
            if qty > left[ln["id"]]:
                raise Refusal(f"{order['number']} has {fmt_qty(left[ln['id']])} of {item['name']} left to deliver, "
                              f"less than {fmt_qty(qty)}.", "over_delivery")
            # the line the delivery falls on is read as it is, and all the open lines of the item together too
            open_lines = [x for x in on if left[x["id"]] > 0] or [ln]
            together.append((sum((to_decimal(x["quantity"]) for x in open_lines), ZERO),
                             sum((left[x["id"]] for x in open_lines), ZERO)))
            before.append(left[ln["id"]])
            left[ln["id"]] -= qty
            picked.append((ln, item, qty, said, fields))
    if not picked:
        raise Refusal(f"Everything on {order['number']} has been delivered.", "nothing_to_deliver")
    guard(ctx, [it for _, it, _, _, _ in picked])
    wanted = [Issued(n, it, q, source(ctx, it, q, said=said, needs="the delivery", lot=fields.get("lot"),
                                      serial=fields.get("serial")), ZERO, **fields)
              for n, (ln, it, q, said, fields) in enumerate(picked) if is_stock(it)]
    return DeliveryPlan(order, when, [(ln, it, q) for ln, it, q, _, _ in picked],
                        preview_issue(ctx, "sales_delivery", when, wanted), left=before, together=together)


def warehouse_service(ctx: Ctx, service: str, **inp) -> dict:
    """One warehouse service, as the sales plugin; while the warehouse plugin is off, a pick is not available."""
    try:
        return call_service(ctx, "sales", f"warehouse.{service}", inp)
    except Refusal as r:
        if r.code == "plugin_not_enabled":
            raise Refusal("Delivering against a pick list needs the warehouse app, which is not switched on in "
                          "these books; deliver without the pick.", "pick_not_available") from None
        raise


def _match_pick(number: str, warehouse_name: str, parts: list[dict],
                asked: list[tuple[dict, Decimal, str | None, dict]] | None) -> dict[str, dict]:
    """The lines the owner named must match the pick: each item on it, from its warehouse, each lot or serial one
    the pick holds, and per item the quantity picked. The expired-lot tick and the reservation a line names go with
    that item's issue; nothing else of a named line changes what is delivered."""
    if asked is None:
        return {}
    picked: dict[str, Decimal] = {}
    for p in parts:
        picked[p["item"]["id"]] = picked.get(p["item"]["id"], ZERO) + p["qty"]
    said: dict[str, Decimal] = {}
    extra: dict[str, dict] = {}
    for k, (item, qty, wh, fields) in enumerate(asked):
        refuse_non_stock_fields(item, fields, k)
        mine = [p for p in parts if p["item"]["id"] == item["id"]]
        if not mine:
            raise Refusal(f"Pick list {number} holds no {item['name']}.", "pick_mismatch", item=item["name"],
                          field=f"items.{k}.item")
        if wh and normalise_name(wh) != normalise_name(warehouse_name):
            raise Refusal(f"Pick list {number} was picked in {warehouse_name}, not {wh}.", "pick_mismatch",
                          field=f"items.{k}.warehouse")
        for name in ("lot", "serial"):
            if fields.get(name) and not any(p[name] and normalise_name(p[name]) == normalise_name(fields[name]) for p in mine):
                raise Refusal(f"Pick list {number} holds no {item['name']} with {name} {fields[name]}.",
                              "pick_mismatch", field=f"items.{k}.{name}")
        said[item["id"]] = said.get(item["id"], ZERO) + qty
        extra.setdefault(item["id"], {}).update(
            {name: fields[name] for name in ("use_expired_lot", "reservation") if name in fields})
    for p in parts:
        iid = p["item"]["id"]
        if said.get(iid, ZERO) != picked[iid]:
            raise Refusal(f"Pick list {number} holds {fmt_qty(picked[iid])} {p['item']['unit']} of "
                          f"{p['item']['name']} picked; the delivery names {fmt_qty(said.get(iid, ZERO))}. A "
                          f"delivery with a pick delivers what was picked.", "pick_mismatch", item=p["item"]["name"],
                          picked=fmt_qty(picked[iid]))
    return extra


def plan_picked_delivery(ctx: Ctx, order: dict, pick_said: str,
                         asked: list[tuple[dict, Decimal, str | None, dict]] | None, when: date) -> DeliveryPlan:
    """A delivery that carries a confirmed pick list of the order: its lines are the pick's, one part for each
    order line, lot and serial, from the pick's warehouse, each issued with its lot and serial; the lines the owner
    named must match them. Each bin the goods were picked from is lowered by what left it, checked now through
    stock's bin services. Never more than is left of an order line."""
    state = _open_for_delivery(ctx, order, when)
    got = warehouse_service(ctx, "pick_for_delivery", pick=pick_said, order=order["id"])
    number, wh = got["number"], got["warehouse"]
    live = {ln["id"]: ln for ln in state.lines}
    left = {ln["id"]: to_decimal(ln["quantity"]) - state.delivered[ln["id"]] for ln in state.lines}
    items = items_by_id(ctx, {pl["item"] for pl in got["lines"]})
    parts: dict[tuple, dict] = {}
    bins: dict[tuple[str, str], Decimal] = {}
    for pl in got["lines"]:
        oline, qty = live.get(pl["order_line"]), to_decimal(pl["quantity"])
        if oline is None:
            raise Refusal(f"{order['number']} changed since pick list {number} was made; cancel the pick list and "
                          "make a new one.", "pick_order_changed", pick=number)
        part = parts.setdefault((pl["order_line"], pl["lot_number"], pl["serial"]), {
            "line": oline, "item": items[pl["item"]], "qty": ZERO, "lot": pl["lot_number"], "serial": pl["serial"],
            "places": []})
        part["qty"] += qty
        part["places"].append({"code": pl["bin_code"] if pl["bin"] else None, "bin": pl["bin"] or None,
                               "lot": pl["lot_number"], "serial": pl["serial"], "qty": qty})
        left[pl["order_line"]] -= qty
        if left[pl["order_line"]] < 0:
            item = items[pl["item"]]
            raise Refusal(f"Pick list {number} holds more {item['name']} than is left to deliver on "
                          f"{order['number']}.", "over_delivery")
        if pl["bin"]:
            bins[(pl["item"], pl["bin"])] = bins.get((pl["item"], pl["bin"]), ZERO) + qty
    extra = _match_pick(number, got["warehouse_name"], list(parts.values()), asked)
    guard(ctx, list(items.values()))
    wanted = [Issued(n, p["item"], p["qty"], source(ctx, p["item"], p["qty"], warehouse_id=wh, needs="the delivery"),
                     ZERO, **named_fields(lot=p["lot"], serial=p["serial"], **extra.get(p["item"]["id"], {})),
                     from_bins=sum((pl["qty"] for pl in p["places"] if pl["code"] is not None), ZERO))
              for n, p in enumerate(parts.values())]
    rows = {tuple(r) for r in got["read_set"]}
    for (item_id, bin_id), qty in bins.items():  # the bin still holds what was picked from it
        out = stock(ctx, "preview_bin_move", item=item_id, warehouse=wh, from_bin=bin_id, quantity=fmt_qty(qty),
                    out=True)
        rows.update(tuple(r) for r in out["read_set"])
    picked = PickedDelivery(got["pick"], number, wh, got["warehouse_name"],
                            {n: p["places"] for n, p in enumerate(parts.values())},
                            [(item_id, bin_id, qty) for (item_id, bin_id), qty in bins.items()], sorted(rows))
    return DeliveryPlan(order, when, [(p["line"], p["item"], p["qty"]) for p in parts.values()],
                        preview_issue(ctx, "sales_delivery", when, wanted), picked)


def deliver(ctx: Ctx, plan: DeliveryPlan, operation_key: str | None) -> dict:
    """The delivery, its stock issued and its cost posted (cost of goods sold against inventory, nothing else), and
    the order's status. The number first, then the chain head, then the stock rows: the engine's one lock order. A
    delivery that carries a pick also lowers each picked bin, once for each part and bin and naming the part's
    entry, so stock records where the entry's goods left; and it marks the pick done, in the same commit, so a
    failure anywhere leaves nothing written."""
    number = next_number(ctx, "DN", plan.when)
    ledger.lock_chain(ctx)
    order = lock_order(ctx, plan.order["id"])
    refuse_if_cancelled(order)  # a cancel that committed after the plan was read
    did = new_id()
    ctx.conn.execute(t.delivery.insert().values(id=did, company_id=ctx.company_id, number=number, order_id=order["id"],
                                                posting_date=plan.when, operation_key=operation_key,
                                                created_at=now()))
    issued = issue(ctx, "sales_delivery", did, plan.when,
                   [Issued(i.key, i.item, i.qty, i.source, ZERO, lot=i.lot, serial=i.serial,
                           use_expired_lot=i.use_expired_lot, reservation=i.reservation, from_bins=i.from_bins)
                    for i in plan.stock.issued])
    if plan.pick is not None:
        for i in issued.issued:  # each part's entry leaves its own bins, so the entry gets a row for each
            taken: dict[str, Decimal] = {}
            for place in plan.pick.places[i.key]:
                if place["bin"] is not None:
                    taken[place["bin"]] = taken.get(place["bin"], ZERO) + place["qty"]
            for bin_id, qty in taken.items():
                stock(ctx, "move_bin_stock", item=i.item["id"], warehouse=plan.pick.warehouse, from_bin=bin_id,
                      quantity=fmt_qty(qty), out=True, entry=i.entry_id)
        warehouse_service(ctx, "finish_pick", pick=plan.pick.pick, delivery=did)
    done = {i.key: i for i in issued.issued}
    lines = summed(issued.lines)
    for n, (oline, item, qty) in enumerate(plan.lines):
        i = done.get(n)
        ctx.conn.execute(t.delivery_line.insert().values(
            id=new_id(), company_id=ctx.company_id, delivery_id=did, order_line_id=oline["id"], currency=ctx.currency,
            warehouse_id=i.source.warehouse if i else None, quantity=qty,
            cost=quantize(i.cost if i else ZERO, ctx.currency), stock_entry_id=i.entry_id if i else None,
            stock_line=i.stock_line if i else None))
    if lines:  # a delivery whose every line costs zero makes no posting
        ledger.post(ctx, plan.when, "sales_delivery", did, lines)
    status = set_order_status(ctx, order)
    detail = {"number": number, "order": order["number"]}
    if plan.pick is not None:
        detail["pick"] = plan.pick.number
    audit(ctx, "deliver_order", "sales_delivery", did, detail=detail)
    return {"id": did, "number": number, "status": status}


# ---------------------------------------------------------------- invoicing an order

@dataclass
class Bill:
    """One invoice line billing an order line's deliveries: the order line, its item, the quantity, the delivery lines
    it covers (oldest delivery first), the kind they were delivered as, and the part of the quantity the old system
    delivered before the move (no delivery line covers it)."""
    order_line: dict
    item: dict
    qty: Decimal
    covers: list[tuple[dict, Decimal]]
    kind: str  # stock when the deliveries it covers moved stock, service when they moved none
    pre_move: Decimal = ZERO


@dataclass
class OrderInvoice:
    order: dict
    lines: list[Bill]


def plan_order_invoice(ctx: Ctx, order: dict) -> OrderInvoice:
    """What has been delivered and not yet invoiced, per order line at the order's rate, each covering its delivery
    lines oldest delivery first. A delivery line counts its quantity less what was invoiced and what sales returns
    took back. An order line whose uninvoiced deliveries are of both kinds (some delivered while its item was a
    service, moving no stock) is billed as one line per kind, in the order of their first delivery, so each line's
    kind holds for its whole quantity. A cancelled order bills nothing.

    The quantity the old system delivered before the move and not yet invoiced is billed at the order's rate too,
    with no cost: it joins the line's first bill, or, with nothing delivered here to bill, makes a bill of its own
    of the service kind, since it moved no stock here."""
    refuse_if_cancelled(order)
    state = order_state(ctx, order)
    items = items_by_id(ctx, {ln["item_id"] for ln in state.lines})
    out = []
    for ln in state.lines:
        covers = [(d, state.uninvoiced(d)) for d in state.deliveries if d["order_line_id"] == ln["id"]]
        by_kind: dict[str, list[tuple[dict, Decimal]]] = {}
        for d, q in covers:
            if q > 0:
                by_kind.setdefault("stock" if d["stock_entry_id"] else "service", []).append((d, q))
        before = state.pre_move_uninvoiced(ln["id"])
        if before > 0 and not by_kind:
            by_kind["service"] = []
        for n, (kind, part) in enumerate(by_kind.items()):
            extra = before if n == 0 and before > 0 else ZERO
            out.append(Bill(ln, items[ln["item_id"]], extra + sum((q for _, q in part), ZERO), part, kind, extra))
    if not out:
        if not state.deliveries and not any(q > 0 for q in state.pre_move.values()):
            raise Refusal(f"Nothing on {order['number']} has been delivered yet, so there is nothing to invoice. "
                          "Deliver the order first.", "nothing_to_invoice")
        raise Refusal(f"Nothing is left to invoice on {order['number']}: what it delivered is already invoiced or "
                      "has come back.", "nothing_to_invoice")
    return OrderInvoice(order, out)


def record_order_cover(ctx: Ctx, plan: OrderInvoice, line_ids: list[str]) -> None:
    """What each invoice line bills: a cover row for each delivery line, and the record of the quantity delivered
    before the move it bills."""
    for bill, line_id in zip(plan.lines, line_ids):
        for d, q in bill.covers:
            ctx.conn.execute(t.invoice_delivery.insert().values(
                id=new_id(), company_id=ctx.company_id, invoice_line_id=line_id, delivery_line_id=d["id"],
                quantity=q))
        if bill.pre_move > 0:
            audit(ctx, PRE_MOVE_BILLED, "sales_invoice_line", line_id,
                  detail={"order_line": bill.order_line["id"], "quantity": format(bill.pre_move, "f")})


# ---------------------------------------------------------------- credit notes

# A card takes 50 warnings of 300 characters (contracts.check_card_bounds): orders past this many share one warning.
ORDERS_WARNED = 10


@dataclass
class Unbilled:
    """A sales order that has delivered goods it has not invoiced, of those a new issue to its customer takes."""
    order_id: str
    number: str
    goods: list[tuple[str, str, Decimal]]  # item id, item name, quantity delivered and not invoiced


def unbilled_orders(ctx: Ctx, customer_id: str, items: dict[str, str]) -> tuple[Unbilled, ...]:
    """For a document that takes these stock items (id to name) out of stock and bills no order: each sales order of
    the same customer that has delivered some of them and not invoiced it yet, by number. Goods delivered before the
    move count; goods delivered while their item was a service left no stock and do not."""
    if not items:
        return ()
    orders = ctx.conn.execute(select(t.order).where(
        t.order.c.company_id == ctx.company_id, t.order.c.customer_id == customer_id,
        t.order.c.status.in_(("partly_delivered", "delivered"))).order_by(t.order.c.number)).mappings().all()
    out = []
    for order in orders:
        state = order_state(ctx, dict(order))
        left: dict[str, Decimal] = {}
        for line in state.lines:
            if line["item_id"] not in items:
                continue
            parts = [state.uninvoiced(dl) for dl in state.deliveries
                     if dl["order_line_id"] == line["id"] and dl["stock_entry_id"]]
            parts.append(state.pre_move_uninvoiced(line["id"]))
            qty = sum((q for q in parts if q > 0), ZERO)
            if qty > 0:
                left[line["item_id"]] = left.get(line["item_id"], ZERO) + qty
        if left:
            out.append(Unbilled(order["id"], order["number"],
                                [(item_id, items[item_id], qty) for item_id, qty in left.items()]))
    return tuple(out)


def _listed(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def card_class(*warned) -> str | None:
    """The policy class of a card that warns of something the owner has to decide: it asks for the owner's card, also
    within a posting limit. `warned` holds what each such warning was made from; with none, the card is as usual."""
    return "ask" if any(warned) else None


def sales_tax_left_out(ctx: Ctx, customer_id: str) -> bool:
    """Whether an order's invoice that names no tax may leave one out for this customer: the books hold a live tax
    for sales and the tax plugin does not hold the customer exempt (it works out no tax at all for an exempt one,
    here asked of one live tax on nothing)."""
    names = _active_tax_names(ctx)
    if not names:
        return False
    worked = call_service(ctx, "sales", "tax.compute", {
        "customer_id": customer_id, "document": "invoice", "date": ctx.today.isoformat(), "currency": ctx.currency,
        "lines": [{"line": 1, "net": "0", "quantity": "1", "taxes": [names[0]]}]})
    return bool(worked["lines"][0]["taxes"])


def warn_second_issue(sh: Shown, ctx: Ctx, customer_id: str, unbilled: tuple[Unbilled, ...]) -> None:
    """The card's warnings that these orders' delivered goods are taken out of stock again."""
    _warn_orders(sh, ctx, [(customer_id, found, None) for found in unbilled])


def warn_second_runs(sh: Shown, ctx: Ctx, seconds: list[tuple[str, tuple[Unbilled, ...], dict]]) -> None:
    """The same for the card of the repeating invoices: for each customer, the orders and by order id the runs, each
    as (schedule number, run number), that take their goods."""
    _warn_orders(sh, ctx, [(customer_id, found, runs[found.order_id]) for customer_id, unbilled, runs in seconds
                           for found in unbilled])


def _warn_orders(sh: Shown, ctx: Ctx, warned: list[tuple[str, Unbilled, list[tuple[str, int]] | None]]) -> None:
    """One warning for each order, and past ORDERS_WARNED on the whole card one for all the rest."""
    said: dict[str, tuple[str, str]] = {}  # by customer: name, and what to do when billing the order
    for customer_id, found, runs in warned[:ORDERS_WARNED]:
        if customer_id not in said:
            said[customer_id] = (customer_name(ctx, customer_id),
                                 " (name any tax due)" if sales_tax_left_out(ctx, customer_id) else "")
        sh.warning(_second_issue(found, runs, *said[customer_id]))
    rest = warned[ORDERS_WARNED:]
    if rest:
        whom = "this customer" if all(runs is None for _, _, runs in rest) else "customers on this card"
        more = (f"{len(rest)} more sales order{'s have' if len(rest) > 1 else ' has'} delivered some of these goods "
                f"to {whom} that are not invoiced yet")
        full = f"{more}: {_listed([found.number for _, found, _ in rest])}."
        sh.warning(full if len(full) <= CARD_WARNING_MAX else f"{more}.")


def _second_issue(found: Unbilled, runs: list[tuple[str, int]] | None, customer: str, note: str) -> str:
    """One order's warning, in the fullest words that fit a card. The order is always named. On an invoice's card a
    long one names neither the goods nor the customer; on the card of the repeating run it keeps the customer and
    the runs, the runs counted up by schedule or, when even that is too long, called the customer's."""
    number = found.number
    goods = _listed([f"{fmt_qty(qty)} {name}" for _, name, qty in found.goods])
    those = "that run" if runs is not None and len(runs) == 1 else "those runs"

    def full(goods: str, customer: str, subject: str, are: str, takes: str) -> str:
        start = (f"Sales order {number} has delivered {goods} to {customer} that {are} not invoiced yet. {subject} "
                 f"{takes} the goods out of stock again. To bill the delivery instead{note}, do not approve this card")
        if runs is None:
            return f"{start} and ask to invoice sales order {number}."
        return f"{start}, ask to invoice sales order {number} and skip {those}."

    if runs is None:
        text = full(goods, customer, "This invoice", "is", "takes")
        if len(text) > CARD_WARNING_MAX:
            text = full("some of these goods", "this customer", "This invoice", "are", "takes")
        return text

    listed = _listed([f"{schedule} run {n}" for schedule, n in runs])
    takes = "takes" if len(runs) == 1 else "take"
    text = full(goods, customer, listed, "is", takes)
    if len(text) <= CARD_WARNING_MAX:
        return text
    text = full("some of these goods", customer, listed, "are", takes)
    if len(text) <= CARD_WARNING_MAX:
        return text

    def short(customer: str, subject: str, takes: str) -> str:
        return (f"Order {number} delivered goods to {customer}, not invoiced yet. {subject} {takes} those goods from "
                f"stock again. To bill the order instead{note}, do not approve; invoice {number} and skip {those}.")

    by_schedule: dict[str, list[str]] = {}
    for schedule, n in runs:
        by_schedule.setdefault(schedule, []).append(str(n))
    counted = "; ".join(f"{schedule} run{'s' if len(ns) > 1 else ''} {', '.join(ns)}"
                        for schedule, ns in by_schedule.items())
    text = short(customer, counted, takes)
    if len(text) <= CARD_WARNING_MAX:
        return text
    text = short(customer, "Each of their runs here", "takes")
    if len(text) <= CARD_WARNING_MAX:
        return text
    room = len(customer) - (len(text) - CARD_WARNING_MAX)
    return short(f"{customer[:room - 3].rstrip()}...", "Each of their runs here", "takes")


@dataclass
class Part:
    """A quantity coming back against one issue: an invoice's own, or a delivery's. It carries the credit line's
    lot and serial, and the stock output's card rows."""
    voucher_type: str
    voucher_id: str
    stock_line: int
    warehouse: str
    warehouse_name: str
    against: str  # the document as the card names it: the invoice's or the delivery's number
    qty: Decimal
    cost: Decimal = ZERO
    entry_id: str | None = None
    lot: str | None = None
    serial: str | None = None
    card_rows: list[dict] | None = None


@dataclass
class CreditLine:
    invoice_line: dict
    number: int  # the invoice line's number on the invoice
    item: dict | None  # none for a line that goes back by amount to its own account
    qty: Decimal  # 1 for a line without an item: its share is the amount
    amount: Decimal
    parts: list[Part]
    inside: Decimal = ZERO  # the price-included tax inside `amount`, which its sales figure leaves out
    account: dict | None = None  # a line without an item: the income account it goes back to

    @property
    def label(self) -> str:
        """What the card calls the line: the item's name, or the text of a line without an item."""
        if self.item is not None:
            return self.item["name"]
        return self.invoice_line["note"] or (self.account["name"] if self.account else f"line {self.number}")


@dataclass
class CreditPlan:
    invoice: dict
    customer: dict
    when: date
    lines: list[CreditLine]
    total: Decimal
    paid: Decimal
    outstanding: Decimal  # after the credit
    status: str           # the invoice's, after the credit
    returns_account: dict
    stock_lines: list[ledger.Line]
    read_set: list[tuple[str, str]]

    def income_lines(self, ctx: Ctx, figure, total) -> list[ledger.Line]:
        """The note's own legs: the returns debits, one per tag group of the credited lines, then the
        receivable credit for the note's total. `figure` is the returns figure (the net credit untaxed,
        the untaxed credit taxed)."""
        return [*returns_legs(ctx, self, figure),
                ledger.Line(ledger.account_by_number(ctx, AR)["id"], credit=total,
                            party_id=self.customer["id"])]

    def posting_lines(self, ctx: Ctx) -> list[ledger.Line]:
        return [*self.income_lines(ctx, self.total, self.total), *self.stock_lines]


def credit_tag_maps(ctx: Ctx, plan: CreditPlan) -> list[dict | None]:
    """Each credited line's tags, in pick order, read back from the invoice line's stored set: a credit
    note copies the tags of the invoice line it credits, so a credited tagged invoice nets to its true
    figure by tag."""
    sids = [cl.invoice_line.get("dimension_set_id") for cl in plan.lines]
    named = dimensions.names_of(ctx, sids)
    return [named[sid] if sid else None for sid in sids]


def returns_legs(ctx: Ctx, plan: CreditPlan, figure) -> list[ledger.Line]:
    """The note's returns debits, with no leg for an account whose lines are all tax inside the price (a share
    that is all tax takes nothing out of the sales figure), as `_returns_legs` gives them. The leg of a deposit
    that a final invoice took off is below zero: it credits the deposit's account, so the deposit stands there
    again."""
    return [ln if ln.debit >= 0 else ledger.Line(ln.account_id, credit=-ln.debit, dimensions=ln.dimensions)
            for ln in _returns_legs(ctx, plan, figure) if ln.debit != 0]


def _returns_legs(ctx: Ctx, plan: CreditPlan, figure) -> list[ledger.Line]:
    """The note's returns debits: one per account and tag group of the credited lines in pick order, each its
    lines' credited amounts less the price-included tax inside them, the last taking the difference when the
    amounts' sum differs from the figure. Goods go to the returns account; a line without an item goes back to
    the account it was posted to. One group keeps the figure, so an untagged credit of goods stays today's single
    debit."""
    maps = credit_tag_maps(ctx, plan)
    accounts = [cl.account["id"] if cl.account is not None else plan.returns_account["id"] for cl in plan.lines]
    if not any(maps) and len(set(accounts)) == 1:
        return [ledger.Line(accounts[0], debit=figure)]
    keys = [(aid, tuple(sorted(m.items())) if m else ()) for aid, m in zip(accounts, maps)]
    order: list = []
    sums: dict = {}
    firsts: dict = {}
    for n, (cl, key) in enumerate(zip(plan.lines, keys)):
        if key not in sums:
            order.append(key)
            sums[key] = Decimal(0)
            firsts[key] = n
        sums[key] += to_decimal(cl.amount) - cl.inside
    if len(order) == 1:
        return [ledger.Line(order[0][0], debit=figure, dimensions=maps[firsts[order[0]]])]
    diff = to_decimal(figure) - sum(sums.values(), Decimal(0))
    return [ledger.Line(key[0], debit=sums[key] + (diff if k == len(order) - 1 else Decimal(0)),
                        dimensions=maps[firsts[key]]) for k, key in enumerate(order)]


def returns_account(ctx: Ctx) -> dict:
    """The sales returns account (its role), or sales income in books whose chart has no such role."""
    row = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.account_type == "sales_returns",
        m.account.c.is_group.is_(False)).order_by(m.account.c.number)).mappings().first()
    return dict(row) if row is not None else ledger.account_by_number(ctx, SALES)


def credited(ctx: Ctx, invoice_line_ids: list[str]) -> dict[str, tuple[Decimal, Decimal]]:
    """Per invoice line: the quantity and amount standing credit notes have taken back so far."""
    out = {k: (ZERO, ZERO) for k in invoice_line_ids}
    if not invoice_line_ids:
        return out
    for r in ctx.conn.execute(select(t.credit_note_line.c.invoice_line_id, t.credit_note_line.c.quantity,
                                     t.credit_note_line.c.amount).where(
            t.credit_note_line.c.company_id == ctx.company_id,
            t.credit_note_line.c.invoice_line_id.in_(invoice_line_ids),
            note_standing(ctx, t.credit_note_line.c.credit_note_id))):
        q, a = out[r.invoice_line_id]
        out[r.invoice_line_id] = (q + to_decimal(r.quantity), a + to_decimal(r.amount))
    return out


def _returned(ctx: Ctx, invoice_line_id: str) -> dict[tuple[str, int], Decimal]:
    """What came back so far against each issue, for the credit lines of one invoice line."""
    r, cl = t.credit_note_return, t.credit_note_line
    out: dict[tuple[str, int], Decimal] = {}
    for row in ctx.conn.execute(select(r.c.original_voucher_id, r.c.original_line, r.c.quantity).join(
            cl, (cl.c.company_id == r.c.company_id) & (cl.c.id == r.c.credit_note_line_id)).where(
            r.c.company_id == ctx.company_id, cl.c.invoice_line_id == invoice_line_id,
            note_standing(ctx, cl.c.credit_note_id))):
        k = (row.original_voucher_id, row.original_line)
        out[k] = out.get(k, ZERO) + to_decimal(row.quantity)
    return out


def _issues_of(ctx: Ctx, inv: dict, line: dict) -> list[Part]:
    """The issues an invoice line's stock left by, latest first, each with what may still come back against it:
    the invoice's own issue, or the deliveries it covers (latest delivery first)."""
    back = _returned(ctx, line["id"])
    own = ctx.conn.execute(select(t.invoice_issue).where(t.invoice_issue.c.company_id == ctx.company_id,
                                                         t.invoice_issue.c.invoice_line_id == line["id"])
                           ).mappings().first()
    names: dict[str, str] = {}
    out = []
    if own is not None:
        rows = [("sales_invoice", inv["id"], own["stock_line"], own["warehouse_id"], inv["number"],
                 to_decimal(own["quantity"]))]
    else:
        d, dl, idl = t.delivery, t.delivery_line, t.invoice_delivery
        rows = [("sales_delivery", r.delivery_id, r.stock_line, r.warehouse_id, r.number, to_decimal(r.quantity))
                for r in ctx.conn.execute(select(dl.c.delivery_id, dl.c.stock_line, dl.c.warehouse_id, d.c.number,
                                                 idl.c.quantity).join(
                    dl, (dl.c.company_id == idl.c.company_id) & (dl.c.id == idl.c.delivery_line_id)).join(
                    d, (d.c.company_id == dl.c.company_id) & (d.c.id == dl.c.delivery_id)).where(
                    idl.c.company_id == ctx.company_id, idl.c.invoice_line_id == line["id"],
                    dl.c.stock_entry_id.is_not(None)).order_by(d.c.posting_date.desc(), d.c.number.desc()))]
    for vtype, vid, sline, wh, against, qty in rows:
        left = qty - back.get((vid, sline), ZERO)
        if left > 0:
            out.append(Part(vtype, vid, sline, wh, names.get(wh, ""), against, left))
    return out


NO_LOT = "no lot"  # the fixed reference of goods that left with no lot


@dataclass
class _Row:
    """What can still come back of one issue entry: the lot and serial it moved, and the quantity."""
    lot: str | None
    serial: str | None
    left: Decimal


@dataclass
class _Pool:
    """One issue a quantity may come back against: the most this ask may take there, and its entries."""
    part: Part
    cap: Decimal
    rows: list[_Row]


def _commas(qty: Decimal) -> str:
    head, dot, tail = fmt_qty(qty).partition(".")
    return f"{int(head):,}{dot}{tail}"


def _same(a: str | None, b: str | None) -> bool:
    return a is not None and b is not None and a.strip().casefold() == b.strip().casefold()


def issue_rows(ctx: Ctx, part: Part) -> list[_Row]:
    """The entries of one issue with what can still come back of each: stock gives the rest of each lot and serial."""
    out = stock(ctx, "returnable", voucher=part.voucher_id, line=part.stock_line)
    return [_Row(r.get("lot"), r.get("serial"), to_decimal(r["left"])) for r in out["rows"]]


def holds_lot(ctx: Ctx, part: Part, lot: str) -> bool:
    """Whether an issue still has goods of the named lot (or, for `no lot`, goods that left with no lot)."""
    return any(r.left > 0 and (_same(r.lot, lot) or (r.lot is None and _same(lot, NO_LOT)))
               for r in issue_rows(ctx, part))


def _used(used: dict, part: Part, row: _Row) -> Decimal:
    return used.get((part.voucher_id, part.stock_line, row.lot, row.serial), ZERO)


def _book(used: dict, part: Part, row: _Row, qty: Decimal) -> None:
    key = (part.voucher_id, part.stock_line, row.lot, row.serial)
    used[key] = used.get(key, ZERO) + qty
    row.left -= qty


def _part_of(pool: _Pool, row: _Row, qty: Decimal, used: dict) -> Part:
    """A part of the pool's issue that takes `qty` from one entry: it names the lot of the entry (`no lot` when the
    issue has more entries and this one has none) and the serial."""
    lot = row.lot if row.lot is not None else (NO_LOT if len(pool.rows) > 1 else None)
    _book(used, pool.part, row, qty)
    pool.cap -= qty
    return replace(pool.part, qty=qty, lot=lot, serial=row.serial)


def _lot_rests(pools: list[_Pool]) -> dict[str | None, Decimal]:
    rests: dict[str | None, Decimal] = {}
    for pool in pools:
        for r in pool.rows:
            if r.left > 0:
                rests[r.lot] = rests.get(r.lot, ZERO) + r.left
    return rests


def _lot_label(lot: str | None, rest: Decimal) -> str:
    return f"Lot {lot} ({_commas(rest)} can come back)" if lot is not None else f"No lot ({_commas(rest)} can come back)"


def _rests_words(rests: dict[str | None, Decimal]) -> str:
    return "; ".join(_lot_label(lot, rest) for lot, rest in rests.items()) or "none"


def take_parts(ctx: Ctx, issues: list[Part], qty: Decimal, item: str, where: str, lot: str | None,
               serial: str | None, used: dict) -> tuple[list[Part], Decimal]:
    """The parts that bring `qty` back against the issues of one line: one part for each lot (and serial) it comes
    back to, and the quantity that no issue could take. `used` is what earlier asks of the same plan already take,
    by (document, line, lot, serial); it is drawn up here.

    A line whose goods moved no lot and no serial keeps one part for each issue, naming the lot and serial that
    were asked. Otherwise: everything that is left comes back one part for each lot; some goods with no lot named
    come back to the one lot that has a rest, and with more lots with a rest that is a question; a named lot takes
    the goods when its rest is enough, else the text gives the rest of each lot, and a delivery that holds it goes
    first. The same holds for serials. `where` names the line in the words."""
    pools = []
    for p in issues:
        cap = p.qty - sum((v for k, v in used.items() if k[:2] == (p.voucher_id, p.stock_line)), ZERO)
        if cap > 0:
            rows = issue_rows(ctx, p)
            for r in rows:
                r.left -= _used(used, p, r)
            pools.append(_Pool(p, cap, rows))
    if not pools:
        return [], qty
    if not any(r.lot is not None or r.serial is not None for pool in pools for r in pool.rows):
        return _plain_parts(pools, qty, lot, serial, used)
    if any(r.serial is not None for pool in pools for r in pool.rows):
        return _serial_parts(pools, qty, item, lot, serial, used)
    return _lot_parts(pools, qty, item, where, lot, serial, used)


def _plain_parts(pools: list[_Pool], qty: Decimal, lot: str | None, serial: str | None,
                 used: dict) -> tuple[list[Part], Decimal]:
    """Parts against the issues as they are, naming the lot and serial that were asked, for stock to check: it
    refuses a lot or serial the item does not take. `no lot` on goods that moved no lot is no lot at all, so the
    parts of one issue share one key."""
    lot = None if not (lot or "").strip() or _same(lot, NO_LOT) else lot
    serial = serial if (serial or "").strip() else None
    parts, need = [], qty
    for pool in pools:
        take = min(need, pool.cap)
        if take <= 0:
            continue
        key = (pool.part.voucher_id, pool.part.stock_line, lot, serial)
        used[key] = used.get(key, ZERO) + take
        parts.append(replace(pool.part, qty=take, lot=lot, serial=serial))
        need -= take
        if need == 0:
            break
    return parts, need


def _serial_parts(pools: list[_Pool], qty: Decimal, item: str, lot: str | None, serial: str | None,
                  used: dict) -> tuple[list[Part], Decimal]:
    cands = [(pool, r) for pool in pools for r in pool.rows if r.left > 0]
    every = cands
    if (lot or "").strip():
        if not any(r.lot is not None for _, r in cands):  # the goods moved no lot: stock refuses the lot
            return _plain_parts(pools, qty, lot, serial, used)
        cands = [(pool, r) for pool, r in cands if _same(r.lot, lot) or (r.lot is None and _same(lot, NO_LOT))]
        if not cands:
            raise Refusal(f"{item} did not leave from lot {lot.strip()}. Can come back: "
                          f"{_rests_words(_lot_rests(pools))}.", "lot_not_on_line", item=item, lot=lot.strip())
    if (serial or "").strip():
        hit = next(((pool, r) for pool, r in cands if _same(r.serial, serial)), None)
        if hit is None and cands is not every and any(_same(r.serial, serial) for _, r in every):
            where_lot = next(r.lot for _, r in every if _same(r.serial, serial))
            raise Refusal(f"{serial.strip()} of {item} did not leave from lot {lot.strip()}: it left from "
                          f"{'Lot ' + where_lot if where_lot is not None else 'no lot'}.", "lot_not_on_line",
                          item=item, lot=lot.strip(), serial=serial.strip())
        if hit is None:  # stock refuses a serial the line did not issue, with the serials to choose from
            pool = pools[0]
            key = (pool.part.voucher_id, pool.part.stock_line, None, serial)
            used[key] = used.get(key, ZERO) + qty
            return [replace(pool.part, qty=qty, lot=None, serial=serial)], ZERO
        return [_part_of(hit[0], hit[1], qty, used)], ZERO
    names = sorted(r.serial for _, r in cands if r.serial is not None)
    if names and qty < sum((Decimal(1) if r.serial is not None else r.left for _, r in cands), ZERO):
        raise Refusal(f"{item} is tracked by serial number: give the serial of each unit.", "serial_required",
                      item=item, choices=[{"label": f"Serial {n}", "ref": n} for n in names])
    parts, need = [], qty
    for pool, r in cands:
        take = min(Decimal(1) if r.serial is not None else r.left, pool.cap, need)
        if take > 0:
            parts.append(_part_of(pool, r, take, used))
            need -= take
    return parts, need


def _lot_parts(pools: list[_Pool], qty: Decimal, item: str, where: str, lot: str | None, serial: str | None,
               used: dict) -> tuple[list[Part], Decimal]:
    if (serial or "").strip():  # the goods moved no serial: stock refuses the serial
        return _plain_parts(pools, qty, lot, serial, used)
    rests = _lot_rests(pools)
    named = (lot or "").strip()
    if not named:
        whole = all(pool.cap >= sum((r.left for r in pool.rows if r.left > 0), ZERO) for pool in pools)
        if whole and qty == sum(rests.values(), ZERO):  # everything that is left: one part for each lot
            parts = []
            for pool in pools:
                parts += [_part_of(pool, r, r.left, used) for r in pool.rows if r.left > 0]
            return parts, ZERO
        if len(rests) > 1:
            labels = [_lot_label(n, rest) for n, rest in rests.items()]
            raise Refusal(f"{item} left from {len(rests)} lots. Which lot do the {fmt_qty(qty)} come back into?",
                          "lot_required", item=item, options=labels, field="lot",
                          choices=[{"label": lb, "ref": n if n is not None else NO_LOT}
                                   for lb, n in zip(labels, rests)])
        if not rests:
            return [], qty
        named = next(iter(rests)) or NO_LOT
    def is_named(n: str | None) -> bool:
        return _same(n, named) or (n is None and _same(named, NO_LOT))

    if not any(is_named(r.lot) for pool in pools for r in pool.rows):
        raise Refusal(f"{item} on {where} did not leave from lot {named}. Can come back: "
                      f"{_rests_words(rests)}.", "lot_not_on_line", item=item, lot=named)
    hits = {n for n in rests if is_named(n)}
    rest = sum((v for n, v in rests.items() if n in hits), ZERO)
    if rest < qty:
        what = f"Lot {named} of {item}" if named.casefold() != NO_LOT else f"{item} with no lot"
        raise Refusal(f"{what} has {_commas(rest)} that can come back, less than {_commas(qty)}. "
                      f"Can come back: {_rests_words(rests)}.", "return_exceeds_lot", item=item, lot=named,
                      left=fmt_qty(rest))
    ordered = sorted(pools, key=lambda pool: not any(r.left > 0 and r.lot in hits for r in pool.rows))  # a delivery that holds the lot first
    parts, need = [], qty
    for pool in ordered:
        for r in pool.rows:
            take = min(need, r.left, pool.cap) if r.lot in hits else ZERO
            if take > 0:
                parts.append(_part_of(pool, r, take, used))
                need -= take
    return parts, need


def sold_from_stock(line: dict) -> bool:
    """Whether an invoice line was sold from stock: by the kind it was written with, never the item's kind now (a
    service sold before its item became a stock item moved no stock, and none comes back)."""
    return line.get("item_kind") == "stock"


def invoice_lines_numbered(ctx: Ctx, inv: dict) -> list[tuple[int, dict]]:
    return list(enumerate(invoice_lines(ctx, inv["id"]), 1))


def discounted_nets(ctx: Ctx, inv: dict, numbered: list[tuple[int, dict]]) -> dict[str, Decimal]:
    """Each invoice line's net less its share of the invoice's discount, keyed by the line's id: the shares the
    invoice's posting took (`line_discounts`: the stored money off over the goods and service lines in their
    order, a line that takes a deposit off having none), so what a credit note takes back adds up to the
    invoice's total. An invoice from a discounted order stores its share of the order's discount as its money
    off, so it splits the same way. No discount leaves each line its net."""
    lines = [ln for _, ln in numbered]
    shares = line_discounts(ctx, [to_decimal(ln["amount"]) for ln in lines],
                            [ln.get("deposit_invoice_id") is not None for ln in lines],
                            to_decimal(inv["discount_amount"]) if inv["discount_amount"] is not None else ZERO,
                            inv["currency"] or ctx.currency)
    return {ln["id"]: to_decimal(ln["amount"]) - share for ln, share in zip(lines, shares)}


def _line_label(ctx: Ctx, n: int, ln: dict, item: dict, left: Decimal, sh_rate: str, where: str | None) -> str:
    frm = f" from {where}" if where else ""
    return (f"line {n}: {fmt_qty(to_decimal(ln['quantity']))} x {item['name']} @ {sh_rate}{frm}, "
            f"{fmt_qty(left)} still returnable")


def plan_stock_return(ctx: Ctx, when: date, parts: list[Part], *, voucher_type: str) -> tuple[list[ledger.Line],
                                                                                             list[tuple[str, str]]]:
    """The stock of a return, for the credit note and the sales return alike: each part back against the issue it
    left by, at that cost, through the stock return preview with the lot and serial it names. Parts keep their
    order; each part's cost and card rows are filled in place. Returns against one issue cost cumulatively, so a
    later part costs the cumulative cost less the earlier parts', exactly as the write will allocate them in order.
    Answers the summed stock lines the posting carries with the sorted read set."""
    against: dict[tuple[str, int, str | None, str | None], tuple[Decimal, Decimal, dict]] = {}
    read_set: list[tuple[str, str]] = []
    for p in parts:
        key = (p.voucher_id, p.stock_line, p.lot, p.serial)
        used, used_cost, _ = against.get(key, (ZERO, ZERO, {}))
        out = stock(ctx, "preview_return", voucher_type=voucher_type, voucher="preview",
                    posting_date=when.isoformat(), original={"voucher": p.voucher_id, "line": p.stock_line},
                    qty=fmt_qty(used + p.qty), **named_fields(lot=p.lot, serial=p.serial))
        p.cost = to_decimal(out["cost"]) - used_cost
        p.card_rows = out.get("card_rows")
        against[key] = (used + p.qty, to_decimal(out["cost"]), out)
        read_set += [tuple(r) for r in out["read_set"]]
    stock_lines = [ln for _, _, out in against.values() for ln in lines_of(out["ledger_lines"])]
    return summed(stock_lines), sorted(set(read_set))


def account_of_line(ctx: Ctx, ln: dict) -> dict:
    """The account a line without an item was posted to: the one it names, else sales."""
    if ln["account_id"] is None:
        return dict(ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.number == SALES)).mappings().one())
    return dict(ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == ln["account_id"])).mappings().one())


def account_words(account: dict) -> str:
    return f"{account['number']} {account['name']}"


def line_label(n: int, ln: dict, account: dict | None) -> str:
    """What a line without an item is called on a card: its text, else its account's name, else its number."""
    return ln["note"] or (account["name"] if account else f"line {n}")


def deposit_number(ctx: Ctx, deposit_id: str) -> str:
    return ctx.conn.execute(select(t.invoice.c.number).where(
        t.invoice.c.company_id == ctx.company_id, t.invoice.c.id == deposit_id)).scalar_one()


def is_deposit(ctx: Ctx, inv: dict) -> bool:
    """Whether the invoice is a deposit asked on a quote."""
    return ctx.conn.execute(select(t.invoice_deposit.c.id).where(
        t.invoice_deposit.c.company_id == ctx.company_id,
        t.invoice_deposit.c.invoice_id == inv["id"])).first() is not None


def refuse_line_that_stays(ctx: Ctx, inv: dict, n: int, ln: dict, *, whole: bool) -> dict:
    """The account of a line without an item that a credit note may take back, or the refusal that says why it
    may not. A line that takes a deposit off goes back only with everything else on the invoice (`whole`), as its
    exact mirror, to the deposit's account. A deposit goes back to its own account, only while no final invoice
    takes it off. A line that is not income (the opening of an old invoice) would change the opening if it went
    back."""
    if ln.get("deposit_invoice_id") is not None:
        if not whole:
            raise Refusal(f"Line {n} of {inv['number']} takes deposit {deposit_number(ctx, ln['deposit_invoice_id'])} "
                          f"off, so it goes back only with everything else on {inv['number']} in one credit note. "
                          f"Credit everything on {inv['number']} to give it back.", "credit_deposit_line")
        return account_of_line(ctx, ln)
    if is_deposit(ctx, inv):
        from .service import netting_final

        final = netting_final(ctx, inv["id"])
        if final is not None:
            raise Refusal(f"{inv['number']} is a deposit that {final['number']} takes off. Credit {final['number']} "
                          f"as a whole first; then {inv['number']} stands again and can be credited.",
                          "deposit_netted")
        return account_of_line(ctx, ln)
    account = account_of_line(ctx, ln)
    if account["root_type"] != "income":
        raise Refusal(f"Line {n} of {inv['number']} is not income (it is {account_words(account)}), so a credit "
                      "note can't take it back. Give a discount or write the invoice off instead.",
                      "credit_line_not_income")
    return account


def deposit_tax_back(ctx: Ctx, lines: list) -> Decimal:
    """The tax added on top of the deposits that these credit lines put back (each deposit's total less its line;
    nothing for a tax inside the price): the note comes to that much less than its lines."""
    out = ZERO
    for cl in lines:
        deposit_id = cl.invoice_line.get("deposit_invoice_id")
        if deposit_id is not None:
            total = ctx.conn.execute(select(t.invoice.c.total).where(
                t.invoice.c.company_id == ctx.company_id, t.invoice.c.id == deposit_id)).scalar_one()
            out += to_decimal(total) + to_decimal(cl.invoice_line["amount"])
    return out


def refuse_deposit_part(ctx: Ctx, inv: dict, left_amount: dict[str, Decimal]) -> None:
    """A deposit goes back as a whole: a credit note of a deposit that leaves any of it is refused."""
    if any(v != 0 for v in left_amount.values()) and is_deposit(ctx, inv):
        raise Refusal(f"{inv['number']} is a deposit, and a deposit goes back as a whole. Credit everything on "
                      f"{inv['number']}.", "deposit_part")


def _undoable_note(ctx: Ctx, inv: dict) -> str | None:
    """The first standing credit note of the invoice whose undo works now, else None."""
    from .reverse_documents import plan_credit_note as plan_note_undo

    notes = ctx.conn.execute(select(t.credit_note.c.number).where(
        t.credit_note.c.company_id == ctx.company_id, t.credit_note.c.invoice_id == inv["id"],
        note_standing(ctx, t.credit_note.c.id)).order_by(t.credit_note.c.number)).scalars().all()
    for number in notes:
        try:
            plan_note_undo(ctx, number, ctx.today)
        except Refusal:
            continue
        return number
    return None


def refuse_final_credit(ctx: Ctx, inv: dict, lines: list, total: Decimal, numbered: list[tuple[int, dict]],
                        nets: dict[str, Decimal], so_far: dict[str, tuple[Decimal, Decimal]]) -> None:
    """On a final invoice whose deposit lines still stand: a credit, with its tax, that takes them back must come
    to more than nothing, and a credit of a part, with its tax, never comes to more than what the invoice still
    comes to (its total less its standing credit notes: the goods less the deposits, each with its tax)."""
    ccy = inv["currency"] or ctx.currency
    deposits = [ln for _, ln in numbered if ln.get("deposit_invoice_id") is not None
                and nets[ln["id"]] - so_far[ln["id"]][1] != 0]
    if not deposits:
        return
    # the note's tax as its plan will add it: on top of its lines (a tax inside the price is in them already), and
    # less the tax of each deposit line that it takes back, as the final stored it
    taxed = total + plan_credit_tax(ctx, inv, [(cl.number, cl.invoice_line, cl.qty, cl.amount) for cl in lines],
                                    so_far, nets).excluded
    if any(cl.invoice_line.get("deposit_invoice_id") is not None for cl in lines):
        if taxed > 0:
            return
        first = _undoable_note(ctx, inv)
        way = (f"Undo {first}, then credit everything on {inv['number']} at once." if first is not None
               else "None of its credit notes can be undone now.")
        raise Refusal(f"What is left on {inv['number']} comes to {fmt(taxed, ccy)} {ccy}: the rest of its lines less "
                      f"the deposit it takes off. A credit note must come to more than nothing. {way}",
                      "credit_rest_nothing", **({"next_action": "reverse_credit_note", "options": [first]}
                                                if first is not None else {}))
    left = to_decimal(inv["total"]) - _standing_total(ctx, t.credit_note, "total", "sales_credit_note", inv["id"])
    if taxed > left:
        names = ", ".join(deposit_number(ctx, ln["deposit_invoice_id"]) for ln in deposits)
        raise Refusal(f"{inv['number']} comes to {fmt(left, ccy)} {ccy} still to credit after the deposit {names} "
                      f"that it takes off, less than a credit of {fmt(taxed, ccy)} {ccy}. Credit everything on "
                      f"{inv['number']}, then invoice what stays.", "credit_over_final")


def plan_credit(ctx: Ctx, inv: dict, asked: list[tuple[dict | None, Decimal | None, int | None, dict]] | None,
                when: date, *, refunding: Decimal = ZERO) -> CreditPlan:
    """What a credit note takes back: each line against one invoice line (asked when the item is on several), at
    that line's rate, its amount allocated cumulatively from the line's net less its share of the invoice's
    discount; its stock back against the issues it left by, at their cost; never more than the invoice still owes
    (no refund, no credit balance). Each asked line carries the lot and serial it named, or none.

    An asked line with no item (`None` first) goes back by amount: the second value is the amount as on the
    invoice line (a tax inside the price is in it), or None for all that is left, and `fields` holds the line's
    exact `text` when it was named by its text. Such a line goes back to its own account, with its tax."""
    if inv["status"] == "written_off":
        raise Refusal(written_off_words(inv), "is_written_off", next_action="reverse_write_off")
    # what can still go back is read from the lines, never from the word: "credited" with money kept is "paid"
    if inv["status"] not in ("submitted", "partly_paid", "paid", "credited"):
        what = {"draft": "a draft, so nothing is owed on it", "cancelled": "cancelled"}.get(inv["status"], inv["status"])
        raise Refusal(f"{inv['number']} is {what}; there is nothing to credit.", "invoice_not_open")
    if when > ctx.today:
        raise Refusal("A credit note can't be dated in the future.", "future_date")
    if when < inv["posting_date"]:
        raise Refusal(f"A credit note dated {when:%d %b %Y} can't credit {inv['number']}, dated "
                      f"{inv['posting_date']:%d %b %Y}.", "credit_before_invoice")
    numbered = invoice_lines_numbered(ctx, inv)
    items = items_by_id(ctx, {ln["item_id"] for _, ln in numbered if ln["item_id"] is not None})
    so_far = credited(ctx, [ln["id"] for _, ln in numbered])
    nets = discounted_nets(ctx, inv, numbered)
    # goods go back by quantity, a line without an item by amount
    left = {ln["id"]: to_decimal(ln["quantity"]) - so_far[ln["id"]][0] for _, ln in numbered
            if ln["item_id"] is not None}
    left_amount = {ln["id"]: nets[ln["id"]] - so_far[ln["id"]][1] for _, ln in numbered if ln["item_id"] is None}
    accounts: dict[str, dict] = {}
    picked: list[tuple[int, dict, Decimal, dict, Decimal | None]] = []  # (number, line, qty, fields, share)
    if asked is None:  # everything: every line in full, each against itself
        for n, ln in numbered:
            if ln["item_id"] is None:
                accounts[ln["id"]] = refuse_line_that_stays(ctx, inv, n, ln, whole=True)
                if left_amount[ln["id"]] != 0:  # a line that takes a deposit off is below zero
                    picked.append((n, ln, Decimal(1), {}, left_amount[ln["id"]]))
            elif left[ln["id"]] > 0:
                picked.append((n, ln, left[ln["id"]], {}, None))
        if not picked:
            raise Refusal(f"Everything on {inv['number']} has already been credited.", "nothing_to_credit")
    else:
        for k, (item, qty, line_no, fields) in enumerate(asked):
            if item is None:
                n, ln = _line_without_item(ctx, inv, numbered, line_no, fields.get("text"), left_amount)
                accounts[ln["id"]] = refuse_line_that_stays(ctx, inv, n, ln, whole=False)
                label = line_label(n, ln, accounts[ln["id"]])
                share = left_amount[ln["id"]] if qty is None else quantize(qty, inv["currency"] or ctx.currency)
                if qty is not None and share != qty:
                    raise Refusal(f"{qty} is not an amount in {inv['currency'] or ctx.currency}: it has more "
                                  "decimal places than the currency has.", "amount_scale")
                if share > left_amount[ln["id"]] or share <= 0:
                    raise Refusal(f"Line {n} of {inv['number']} ({label}) has {left_amount[ln['id']]} still to "
                                  f"credit (of {nets[ln['id']]} invoiced), less than {share}.", "over_credit")
                left_amount[ln["id"]] -= share
                picked.append((n, ln, Decimal(1), fields, share))
                continue
            on = [(n, ln) for n, ln in numbered if ln["item_id"] == item["id"]]
            if not on:
                raise Refusal(f"{inv['number']} has no {item['name']} on it.", "item_not_on_invoice")
            if line_no is not None:
                on = [(n, ln) for n, ln in on if n == line_no]
                if not on:
                    raise Refusal(f"Line {line_no} of {inv['number']} is not {item['name']}.", "invoice_line_unknown")
            if len(on) > 1:
                labels = [_line_label(ctx, n, ln, item, left[ln["id"]], fmt_rate(ln["rate"], ctx.currency),
                                      _line_warehouse(ctx, inv, ln)) for n, ln in on]
                raise Refusal(f"{item['name']} is on {len(on)} lines of {inv['number']}: {'; '.join(labels)}. "
                              "Which line?", "invoice_line_ambiguous", options=labels, field="invoice_line",
                              choices=[{"label": lb, "ref": n} for lb, (n, _) in zip(labels, on)])
            n, ln = on[0]
            refuse_unstocked_credit_fields(inv["number"], n, ln, fields, k)
            if qty > left[ln["id"]]:
                raise Refusal(f"Line {n} of {inv['number']} has {fmt_qty(left[ln['id']])} of {item['name']} still "
                              f"to credit (of {fmt_qty(to_decimal(ln['quantity']))} invoiced), less than "
                              f"{fmt_qty(qty)}.", "over_credit")
            left[ln["id"]] -= qty
            picked.append((n, ln, qty, fields, None))
        refuse_deposit_part(ctx, inv, left_amount)
        # a note that takes all that is left of every other line takes the deposits off too, as their mirror
        rest = [(n, ln) for n, ln in numbered if ln.get("deposit_invoice_id") is not None
                and left_amount[ln["id"]] != 0]
        if rest and not any(left.values()) and not any(
                v for k, v in left_amount.items() if k not in {ln["id"] for _, ln in rest}):
            for n, ln in rest:
                accounts[ln["id"]] = refuse_line_that_stays(ctx, inv, n, ln, whole=True)
                picked.append((n, ln, Decimal(1), {}, left_amount[ln["id"]]))
                left_amount[ln["id"]] = ZERO
    guard(ctx, [items[ln["item_id"]] for _, ln, _, _, _ in picked if ln["item_id"] is not None and sold_from_stock(ln)])
    lines: list[CreditLine] = []
    taken: dict[str, Decimal] = {}  # quantity this credit note already takes per invoice line (several asks)
    split_used: dict[tuple[str, int, str | None, str | None], Decimal] = {}  # per issue, lot and serial: what earlier
    # picked lines already take
    every_part: list[Part] = []
    for n, ln, qty, fields, share in picked:
        if ln["item_id"] is None:  # a line without an item: the share is the amount, as on the invoice line
            lines.append(CreditLine(ln, n, None, Decimal(1), share, [], account=accounts[ln["id"]]))
            continue
        q_inv, l_amt = to_decimal(ln["quantity"]), nets[ln["id"]]
        before_q = so_far[ln["id"]][0] + taken.get(ln["id"], ZERO)
        before_a = so_far[ln["id"]][1] + sum((c.amount for c in lines if c.invoice_line["id"] == ln["id"]), ZERO)
        amount = quantize(l_amt * (before_q + qty) / q_inv, ctx.currency) - before_a  # cumulative (round(L x C/Q))
        taken[ln["id"]] = taken.get(ln["id"], ZERO) + qty
        item = items[ln["item_id"]]
        parts: list[Part] = []
        if sold_from_stock(ln):
            parts, need = take_parts(ctx, _issues_of(ctx, inv, ln), qty, item["name"], f"line {n} of {inv['number']}",
                                     fields.get("lot"), fields.get("serial"), split_used)
            every_part += parts
            if need > 0:
                raise Refusal(f"Only {fmt_qty(qty - need)} of {item['name']} on line {n} can still come back into "
                              "stock.", "return_exceeds_issue")
            names = {w["warehouse"]: w["name"] for w in holdings(ctx, item)}
            for p in parts:
                p.warehouse_name = names.get(p.warehouse, "")
        lines.append(CreditLine(ln, n, item, qty, amount, parts))
    stock_lines, read_set = plan_stock_return(ctx, when, every_part, voucher_type="sales_credit_note")
    total = sum((c.amount for c in lines), ZERO)
    refuse_final_credit(ctx, inv, lines, total, numbered, nets, so_far)
    if total <= 0:
        raise Refusal("That credit comes to nothing at the currency's smallest unit.", "nothing_to_credit")
    owed = to_decimal(inv["outstanding"]) + refunding
    # the tax on top of the deposits that a whole credit puts back lowers the note; the taxed total is checked again
    total_less = total - deposit_tax_back(ctx, lines)
    if total_less > owed:
        raise Refusal(f"{inv['number']} owes {owed} now; a credit of {total_less} would leave money owed to the "
                      "customer. To give the money back with the credit note, send refund_from with the bank account.",
                      "refund_not_available")
    paid = paid_on(ctx, inv["id"])  # payments less money given back on it
    after = owed - total_less
    customer = dict(ctx.conn.execute(select(m.party).where(m.party.c.company_id == ctx.company_id,
                                                           m.party.c.id == inv["customer_id"])).mappings().one())
    status = invoice_status(ctx, inv, after, "credit_note", kept=-refunding, credits=total)
    plan = CreditPlan(inv, customer, when, lines, total, paid, after, status, returns_account(ctx),
                      stock_lines, read_set)
    ledger.check_post(ctx, when, "sales_credit_note", None, plan.posting_lines(ctx))  # a posting the books refuse
    return plan


def _line_without_item(ctx: Ctx, inv: dict, numbered: list[tuple[int, dict]], line_no: int | None,
                       text: str | None, left_amount: dict[str, Decimal]) -> tuple[int, dict]:
    """The one line without an item that an ask names: by its number, or by its exact text. Two that fit are
    asked about, with the lines as choices."""
    bare = [(n, ln) for n, ln in numbered if ln["item_id"] is None]
    if line_no is not None:
        if not any(n == line_no for n, _ in numbered):
            raise Refusal(f"{inv['number']} has no line {line_no}.", "invoice_line_unknown")
        on = [(n, ln) for n, ln in bare if n == line_no]
        if not on:
            raise Refusal(f"Line {line_no} of {inv['number']} has an item, so it goes back by quantity.",
                          "invoice_line_unknown")
    else:
        on = [(n, ln) for n, ln in bare if (ln["note"] or "") == text]
        if not on:
            raise Refusal(f"{inv['number']} has no line with the text \"{text}\".", "invoice_line_unknown")
    if len(on) > 1:
        labels = [f"line {n}: {ln['note']} {to_decimal(ln['amount'])}, {left_amount[ln['id']]} still to credit"
                  for n, ln in on]
        raise Refusal(f"{len(on)} lines of {inv['number']} read \"{text}\": {'; '.join(labels)}. Which line?",
                      "invoice_line_ambiguous", options=labels, field="invoice_line",
                      choices=[{"label": lb, "ref": n} for lb, (n, _) in zip(labels, on)])
    return on[0]


def _line_warehouse(ctx: Ctx, inv: dict, ln: dict) -> str | None:
    """Where an invoice line's stock left from, for the line question: the invoice's own issue's warehouse."""
    wh = ctx.conn.execute(select(t.invoice_issue.c.warehouse_id).where(
        t.invoice_issue.c.company_id == ctx.company_id, t.invoice_issue.c.invoice_line_id == ln["id"])).scalar()
    if wh is None:
        return None
    item = items_by_id(ctx, [ln["item_id"]])[ln["item_id"]]
    return next((w["name"] for w in holdings(ctx, item) if w["warehouse"] == wh), None)


def return_part(ctx: Ctx, voucher_type: str, voucher_id: str, when: date, part: Part) -> dict:
    """One part back into stock against the issue it left by, with the lot and serial the part names.

    The one stock return of the sales plugin: every commit that takes goods back — the untaxed and
    taxed credit notes, the sales return — calls stock's return here, so the approval takes back the
    same unit the card previewed. Stock's output is handed back unchanged."""
    return stock(ctx, "return_in", voucher_type=voucher_type, voucher=voucher_id,
                 posting_date=when.isoformat(), original={"voucher": part.voucher_id, "line": part.stock_line},
                 qty=fmt_qty(part.qty), **named_fields(lot=part.lot, serial=part.serial))


def credit_line_values(ctx: Ctx, note_id: str, line_id: str, line_no: int, cl: CreditLine) -> dict:
    """The stored row of one credit line, for the untaxed and the taxed commit alike. Goods keep the invoice
    line's rate; a line without an item is one unit whose rate and amount are its share, with its account and
    its text."""
    values = dict(id=line_id, company_id=ctx.company_id, credit_note_id=note_id, currency=ctx.currency,
                  line_no=line_no, invoice_line_id=cl.invoice_line["id"], quantity=cl.qty, amount=cl.amount)
    if cl.item is not None:
        return {**values, "item_id": cl.item["id"], "rate": cl.invoice_line["rate"]}
    return {**values, "item_id": None, "rate": cl.amount, "account_id": cl.account["id"],
            "note": cl.invoice_line["note"], "deposit_invoice_id": cl.invoice_line.get("deposit_invoice_id")}


def credit(ctx: Ctx, plan: CreditPlan, operation_key: str | None) -> dict:
    """The credit note, its lines and their stock back (one return per issue), its posting, and the invoice's
    outstanding (conditional on the outstanding read): no payment, refund or allocation row. The number first,
    then the chain head, then the stock rows."""
    inv = plan.invoice
    number = next_credit_note_number(ctx, plan.when)
    ledger.lock_chain(ctx)
    cid = new_id()
    ctx.conn.execute(t.credit_note.insert().values(
        id=cid, company_id=ctx.company_id, number=number, invoice_id=inv["id"], customer_id=inv["customer_id"],
        posting_date=plan.when, currency=ctx.currency, total=plan.total, operation_key=operation_key,
        created_at=now()))
    stock_lines: list[ledger.Line] = []
    stored: list[tuple[int, str, object]] = []
    line_taxes = getattr(plan, "line_taxes", None)
    for k, cl in enumerate(plan.lines, 1):
        lid = new_id()
        ctx.conn.execute(t.credit_note_line.insert().values(**credit_line_values(ctx, cid, lid, k, cl)))
        if line_taxes:
            stored.append((k, lid, line_taxes[k - 1]))
        for p in cl.parts:
            out = return_part(ctx, "sales_credit_note", cid, plan.when, p)
            stock_lines += lines_of(out["ledger_lines"])
            ctx.conn.execute(t.credit_note_return.insert().values(
                id=new_id(), company_id=ctx.company_id, credit_note_line_id=lid, currency=ctx.currency,
                original_voucher_type=p.voucher_type, original_voucher_id=p.voucher_id, original_line=p.stock_line,
                warehouse_id=p.warehouse, quantity=p.qty, cost=to_decimal(out["cost"]), stock_entry_id=out["entry_id"]))
    lines = [*plan.income_lines(ctx, plan.total, plan.total), *summed(stock_lines)]
    ledger.post(ctx, plan.when, "sales_credit_note", cid, lines)
    # taxes that come to 0.00 post nothing but are still stored, as the invoice stored them
    store_tax_lines(ctx, "sales_credit_note", cid, plan.when, "sales_credit_note_line",
                    [(k, lid, slot) for k, lid, slot in stored if slot.taxes], "out", sign=-1)
    res = ctx.conn.execute(t.invoice.update().where(
        t.invoice.c.id == inv["id"], t.invoice.c.outstanding == inv["outstanding"],
        t.invoice.c.functional_outstanding == inv["functional_outstanding"]).values(
        outstanding=plan.outstanding,
        functional_outstanding=to_decimal(inv["functional_outstanding"]) - plan.total,
        status=plan.status))
    if res.rowcount != 1:
        raise Refusal("That invoice changed while the credit note was being saved; nothing was saved.", "conflict")
    audit(ctx, "create_credit_note", "sales_credit_note", cid, detail={"number": number, "total": str(plan.total),
                                                                      "invoice": inv["number"]})
    return {"id": cid, "number": number}
