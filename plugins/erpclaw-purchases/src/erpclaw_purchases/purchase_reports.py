"""Four purchasing reports, offered through `get_report` by the report declaration.

- `open_purchase_orders`: the orders neither cancelled nor closed, oldest first, with what is billed and the
  open value of each;
- `purchase_order_status`: one order's lines, ordered, received, billed and paid;
- `supplier_purchase_history`: each supplier's ordered, billed and paid totals, paid being every payment to the
  supplier that stands and every delivery paid at once that stands, with the part of it on old bills and the part on
  deliveries without a bill as lines of their own, and the deliveries that are still owed with no bill, counted
  with what is owed on them;
- `received_not_billed`: each stock order line whose received goods still wait on 2300 for their bill.

Each reads this plugin's own tables, its shared figures (an order line's progress from the progress
module, the payments standing on a bill from the bills module) and the core's tables only, with SELECT
only: nothing posts and nothing is stored. The reports show the orders as they stand today, so a period or a
past `as_of` is refused. Opening bills (brought in from earlier books) bill no order and are no buying of
these books: they are left out. Every figure is books money; orders and goods bills are in the books'
currency.
"""
from __future__ import annotations

from decimal import Decimal, localcontext

from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core import payables
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Result, Shown
from erpclaw_core.declarations import Report
from erpclaw_core.money import fmt, fmt_qty, quantize, share_of, to_decimal
from erpclaw_core.plugins import call_service
from erpclaw_core.payable_tables import supplier_payable, supplier_payment, supplier_payment_allocation

from . import order_tables as ot
from . import progress as pg
from .bills import VOUCHER
from .queries import deliveries_without_a_bill
from .tables import purchase_bill, purchase_bill_line

OPEN_ORDERS = "open_purchase_orders"
ORDER_STATUS = "purchase_order_status"
SUPPLIER_HISTORY = "supplier_purchase_history"
RECEIVED_NOT_BILLED = "received_not_billed"

FINAL = ("cancelled", "closed")
TEXT_ROWS = 50
ZERO = Decimal(0)
OPENING_ITEM = "opening"  # the source of a payable item that an opening position made


# ---------------------------------------------------------------- shared reads

def _today_only(ctx: Ctx, inp) -> None:
    """These reports show the rows as they are now: a period, or an `as_of` before today, is refused."""
    if getattr(inp, "period", None) is not None:
        raise Refusal("This report shows the orders as they stand today.", "report_date_unsupported",
                      field="period")
    as_of = getattr(inp, "as_of", None)
    if as_of is not None and as_of < ctx.today:
        raise Refusal("This report shows the orders as they stand today.", "report_date_unsupported",
                      field="as_of")


def _money(value: Decimal, currency: str) -> str:
    return format(quantize(value, currency), "f")


def _supplier(ctx: Ctx, inp) -> dict | None:
    said = getattr(inp, "supplier", None)
    return masters.find_supplier(ctx, said) if said else None


def _names(ctx: Ctx) -> dict[str, str]:
    return dict(ctx.conn.execute(select(m.party.c.id, m.party.c.name).where(
        m.party.c.company_id == ctx.company_id)).all())


def _orders(ctx: Ctx, supplier: dict | None) -> list[dict]:
    """The company's orders, of one supplier when named, by date and number."""
    po = ot.purchase_order
    q = select(po).where(po.c.company_id == ctx.company_id)
    if supplier is not None:
        q = q.where(po.c.supplier_id == supplier["id"])
    return [dict(r) for r in ctx.conn.execute(q.order_by(po.c.order_date, po.c.number)).mappings()]


def _tail(total: int, shown: int) -> str:
    return f"  plus {total - shown} more rows." if total > shown else ""


def _books(ctx: Ctx, value: Decimal, currency: str, bill: dict) -> Decimal:
    """An amount in `currency` on a bill, in books money: as it is in the books' currency, else at the bill's
    own rate (its books total over its total)."""
    if currency == ctx.currency or value == 0:
        return value
    with localcontext() as context:
        context.prec = 60
        return quantize(value * to_decimal(bill["functional_total"]) / to_decimal(bill["total"]), ctx.currency)


def _paid_by_bill(ctx: Ctx, bills: dict[str, dict], chosen) -> dict[str, Decimal]:
    """What payments have paid on each bill, in books money: on each of the bill's payable items, the
    allocations of the payments still standing (the bills module's `live_bill_payments`). The items are the
    bill's own and the goods receipt item it took over, which keeps the receipt's source and carries the
    bill's number. A credit is no payment and never counts. `chosen` selects the ids of `bills` (or more of
    them), so the statements carry no parameter for each bill."""
    if not bills:
        return {}
    item, bill = supplier_payable, purchase_bill
    alloc, payment = supplier_payment_allocation, supplier_payment
    # One row for each allocation of each item, its payment only when it still stands (as `live_bill_payments`).
    columns = (item.c.id, item.c.currency, alloc.c.amount, payment.c.id.label("payment_id"))

    def with_payments(query):
        return query.outerjoin(alloc, (alloc.c.company_id == item.c.company_id) & (alloc.c.payable_id == item.c.id)
                               ).outerjoin(payment, (payment.c.company_id == alloc.c.company_id)
                                           & (payment.c.id == alloc.c.payment_id) & (payment.c.status == "posted"))

    paid: dict[tuple[str, str], Decimal] = {}  # (bill, item): each item's sum is taken to books money by itself
    currencies: dict[str, str] = {}
    own = with_payments(select(item.c.source_id.label("bill_id"), *columns)).where(
        item.c.company_id == ctx.company_id, item.c.source_type == VOUCHER, item.c.source_id.in_(chosen))
    # Matched as list_bills matches it: the receipt source, the bill's number, its company and its supplier.
    taken = with_payments(select(bill.c.id.label("bill_id"), *columns).select_from(bill.join(
        item, (item.c.company_id == bill.c.company_id) & (item.c.supplier_id == bill.c.supplier_id)
        & (item.c.source_type == payables.DELIVERY) & (item.c.source_number == bill.c.number)))).where(
        bill.c.company_id == ctx.company_id, bill.c.id.in_(chosen))
    for query in (own, taken):
        _add_paid((r for r in ctx.conn.execute(query).mappings() if r["bill_id"] in bills), paid, currencies)
    out: dict[str, Decimal] = {}
    for (bill_id, item_id), amount in paid.items():
        out[bill_id] = out.get(bill_id, ZERO) + _books(ctx, amount, currencies[item_id], bills[bill_id])
    return out


def _add_paid(rows, paid: dict[tuple[str, str], Decimal], currencies: dict[str, str]) -> None:
    """Add each row's allocation to its item's sum; an allocation of a payment that no longer stands adds 0."""
    for r in rows:
        key = (r["bill_id"], r["id"])
        amount = ZERO if r["payment_id"] is None else to_decimal(r["amount"])
        paid[key] = paid.get(key, ZERO) + amount
        currencies[r["id"]] = r["currency"]


def _paid_split(ctx: Ctx, supplier_id: str | None) -> tuple[dict[str, Decimal], dict[str, Decimal], dict[str, Decimal]]:
    """What each supplier was paid, in books money, from every payment that stands (one that was undone counts
    nothing), whatever it paid: the whole payment, a part of it on account too, and every delivery that was paid at
    once and stands. Then the part of it that went on old bills (opening items brought from earlier books) and
    the part on deliveries that no bill took over, those paid at once among them."""
    pay, alloc, item = supplier_payment, supplier_payment_allocation, supplier_payable
    query = select(pay.c.supplier_id, pay.c.functional_amount).where(
        pay.c.company_id == ctx.company_id, pay.c.status == "posted")
    if supplier_id is not None:
        query = query.where(pay.c.supplier_id == supplier_id)
    paid: dict[str, Decimal] = {}
    for sid, value in ctx.conn.execute(query).all():
        paid[sid] = paid.get(sid, ZERO) + to_decimal(value)
    old: dict[str, Decimal] = {}
    delivered: dict[str, Decimal] = {}
    on = (select(item.c.supplier_id, item.c.source_type, item.c.source_id, item.c.source_number,
                 alloc.c.functional_amount)
          .select_from(alloc.join(pay, (pay.c.company_id == alloc.c.company_id) & (pay.c.id == alloc.c.payment_id))
                       .join(item, (item.c.company_id == alloc.c.company_id) & (item.c.id == alloc.c.payable_id)))
          .where(alloc.c.company_id == ctx.company_id, pay.c.status == "posted",
                 item.c.source_type.in_((OPENING_ITEM, payables.DELIVERY, VOUCHER))))
    if supplier_id is not None:
        on = on.where(item.c.supplier_id == supplier_id)
    taken = {(r.supplier_id, r.number) for r in ctx.conn.execute(select(
        purchase_bill.c.supplier_id, purchase_bill.c.number).where(
        purchase_bill.c.company_id == ctx.company_id, purchase_bill.c.status == "submitted"))}
    opening_bills = set(ctx.conn.execute(select(purchase_bill.c.id).where(
        purchase_bill.c.company_id == ctx.company_id, purchase_bill.c.opening.is_(True))).scalars())
    for sid, kind, source, number, value in ctx.conn.execute(on).all():
        if kind == OPENING_ITEM or (kind == VOUCHER and source in opening_bills):
            old[sid] = old.get(sid, ZERO) + to_decimal(value)
        elif kind == payables.DELIVERY and (sid, number) not in taken:
            delivered[sid] = delivered.get(sid, ZERO) + to_decimal(value)
    for sid, value in _paid_at_once(ctx, supplier_id).items():
        paid[sid] = paid.get(sid, ZERO) + value
        delivered[sid] = delivered.get(sid, ZERO) + value
    return paid, old, delivered


def _paid_at_once(ctx: Ctx, supplier_id: str | None) -> dict[str, Decimal]:
    """The value of each supplier's deliveries that were paid at once and have not been undone. A delivery makes
    no supplier payment when it is paid at once, so the stock read of the supplier's receipts is the place."""
    out: dict[str, Decimal] = {}
    if ctx.conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == payables.DELIVERY).limit(1)).first() is None:
        return out
    ids = [supplier_id] if supplier_id is not None else sorted(ctx.conn.execute(select(m.party.c.id).where(
        m.party.c.company_id == ctx.company_id, m.party.c.kind == "supplier")).scalars())
    for sid in ids:
        try:
            got = call_service(ctx, "purchases", "stock.goods_receipts", {"supplier": sid, "paid_now": True})
        except Refusal as refusal:
            if refusal.code in ("supplier_unknown", "plugin_not_enabled"):
                continue
            raise
        for receipt in got["receipts"]:
            if receipt["settlement"] == "paid_now" and not receipt["reversed"]:
                out[sid] = out.get(sid, ZERO) + to_decimal(receipt["total"])
    return out



def _paid_shares(ctx: Ctx, order_line_ids: list[str]) -> dict[str, Decimal]:
    """Each order line's paid value: the paid amount of each submitted bill that bills the line, shared over
    that bill's lines in line order by cumulative share of the line amounts, so a bill's shares add up to
    what is paid on it; a line takes the shares of every bill line that bills it."""
    if not order_line_ids:
        return {}
    bl, bill = purchase_bill_line, purchase_bill
    billing = (select(bill.c.id, bill.c.total, bill.c.functional_total)
               .join(bl, (bill.c.company_id == bl.c.company_id) & (bill.c.id == bl.c.bill_id))
               .where(bl.c.company_id == ctx.company_id, bl.c.order_line_id.in_(order_line_ids),
                      bill.c.status == "submitted", bill.c.opening.is_(False)))
    billing_bills = {r["id"]: dict(r) for r in ctx.conn.execute(billing).mappings()}
    bill_ids = sorted(billing_bills)
    paid = _paid_by_bill(ctx, billing_bills, billing.with_only_columns(bill.c.id))
    lines: dict[str, list[dict]] = {}
    if bill_ids:
        for r in ctx.conn.execute(select(bl.c.id, bl.c.bill_id, bl.c.line_no, bl.c.order_line_id, bl.c.amount)
                                  .where(bl.c.company_id == ctx.company_id, bl.c.bill_id.in_(bill_ids))
                                  ).mappings():
            lines.setdefault(r["bill_id"], []).append(dict(r))
    wanted = set(order_line_ids)
    out = {line_id: ZERO for line_id in order_line_ids}
    for bill_id in bill_ids:
        amount = paid.get(bill_id, ZERO)
        on_bill = sorted(lines.get(bill_id, []), key=lambda r: (r["line_no"] is None, r["line_no"] or 0, r["id"]))
        whole = sum((to_decimal(r["amount"]) for r in on_bill), ZERO)
        if amount == 0 or whole == 0:
            continue
        done, taken = ZERO, ZERO
        for r in on_bill:
            done += to_decimal(r["amount"])
            share = share_of(amount, done, whole, taken, ctx.currency)
            taken += share
            if r["order_line_id"] in wanted:
                out[r["order_line_id"]] += share
    return out


# ---------------------------------------------------------------- open purchase orders

def build_open_orders(ctx: Ctx, inp) -> Result:
    """The orders neither cancelled nor closed, oldest first, of one supplier or one requester when named, and
    only those older than `old_days` when given. Each row: the order's total, what is billed (billed value
    less credited) and its open value (total less billed plus credited, as the progress module counts it);
    the total is the sum of the open values."""
    _today_only(ctx, inp)
    supplier = _supplier(ctx, inp)
    requester = (getattr(inp, "requester", None) or "").strip()
    old_days = getattr(inp, "old_days", None)
    names = _names(ctx)
    rows = []
    for order in _orders(ctx, supplier):
        if order["status"] in FINAL:
            continue
        if requester and (order["requester"] or "").strip().casefold() != requester.casefold():
            continue
        if old_days is not None and (ctx.today - order["order_date"]).days <= old_days:
            continue
        figures = pg.order_figures(ctx, order)
        rows.append({"order": order["number"], "supplier": names.get(order["supplier_id"], order["supplier_id"]),
                     "status": order["status"], "order_date": order["order_date"],
                     "total": to_decimal(order["total"]),
                     "billed": figures["billed_value"] - figures["credited_value"],
                     "open_value": figures["open_value"]})
    total = sum((r["open_value"] for r in rows), ZERO)
    sh = Shown(ctx.currency)
    who = []
    if supplier is not None:
        who.append(f"from {supplier['name']}")
    if requester:
        who.append(f"asked for by {requester}")
    if old_days is not None:
        who.append(f"older than {old_days} days")
    head = "Open purchase orders" + (" " + ", ".join(who) if who else "")
    shown = [sh.amount(total, "open_value")]
    if not rows:
        text = f"{head}: none; open value {shown[0]} {ctx.currency}."
    else:
        lines = [f"{head}: {len(rows)}, open value {shown[0]} {ctx.currency}."]
        for r in rows[:TEXT_ROWS]:
            shown.append(sh.amount(r["open_value"], "open_value", r["order"]))
            lines.append(f"  {r['order']}  {r['order_date']:%d %b %Y}  {r['supplier']}  {r['status']}  "
                         f"total {fmt(r['total'], ctx.currency)}, billed {fmt(r['billed'], ctx.currency)}, "
                         f"open {shown[-1]}")
        tail = _tail(len(rows), TEXT_ROWS)
        if tail:
            lines.append(tail)
        text = "\n".join(lines)
    data = {"report": OPEN_ORDERS, "count": len(rows), "total": _money(total, ctx.currency),
            "rows": [{"order": r["order"], "supplier": r["supplier"], "status": r["status"],
                      "order_date": r["order_date"].isoformat(), "total": _money(r["total"], ctx.currency),
                      "billed": _money(r["billed"], ctx.currency),
                      "open_value": _money(r["open_value"], ctx.currency)} for r in rows]}
    return Result(text, data, shown, sh.amounts)


# ---------------------------------------------------------------- purchase order status

def build_order_status(ctx: Ctx, inp) -> Result:
    """One order's lines in line order: ordered, received and billed, each as a quantity and a value, and the
    paid value. Received counts accepted goods less returns (a service line has none); billed counts the
    goods and service lines of submitted bills less credits, the value likewise. The paid value counts
    payments only, never a credit: each bill's paid amount shared over its lines, so the shares add up to
    what is paid on the bill."""
    _today_only(ctx, inp)
    said = getattr(inp, "order", None)
    if not said:
        raise Refusal("Name the order.", "order_missing", field="order")
    order = pg.find_order(ctx, said)
    lines = pg.order_lines(ctx, order["id"])
    entries = {e["line_no"]: e for e in pg.line_progress(ctx, order["id"])}
    paid = _paid_shares(ctx, [ln["id"] for ln in lines])
    supplier = _names(ctx).get(order["supplier_id"], order["supplier_id"])
    sh = Shown(ctx.currency)
    text = [f"Purchase order {order['number']} for {supplier}, status {order['status']}: "
            f"{len(lines)} line{'s' if len(lines) != 1 else ''}."]
    rows, figures = [], []
    for ln in lines:
        entry = entries[ln["line_no"]]
        of = f"{order['number']} line {ln['line_no']}"
        ordered_value = to_decimal(ln["amount"])
        billed_value = entry["billed_value"] - entry["credited_value"]
        paid_value = paid.get(ln["id"], ZERO)
        shown = (sh.amount(ordered_value, "ordered_value", of), sh.amount(entry["received_value"], "received_value", of),
                 sh.amount(billed_value, "billed_value", of), sh.amount(paid_value, "paid_value", of))
        figures += shown
        text.append(f"  Line {ln['line_no']} {entry['item']}: ordered {fmt_qty(entry['ordered'])} for {shown[0]}, "
                    f"received {fmt_qty(entry['received'])} for {shown[1]}, "
                    f"billed {fmt_qty(entry['billed'])} for {shown[2]}, paid {shown[3]}.")
        rows.append({"order": order["number"], "line": ln["line_no"], "item": entry["item"],
                     "ordered": fmt_qty(entry["ordered"]), "ordered_value": _money(ordered_value, ctx.currency),
                     "received": fmt_qty(entry["received"]),
                     "received_value": _money(entry["received_value"], ctx.currency),
                     "billed": fmt_qty(entry["billed"]), "billed_value": _money(billed_value, ctx.currency),
                     "paid_value": _money(paid_value, ctx.currency)})
    data = {"report": ORDER_STATUS, "order": order["number"], "count": len(rows), "rows": rows}
    return Result("\n".join(text), data, figures, sh.amounts)


# ---------------------------------------------------------------- supplier purchase history

def _credits_by_bill(ctx: Ctx, bills: dict[str, dict], chosen) -> dict[str, Decimal]:
    """The supplier credits on each bill, in books money: a credit in another currency at its bill's rate."""
    if not bills:
        return {}
    out: dict[str, Decimal] = {}
    for r in ctx.conn.execute(select(ot.supplier_credit.c.bill_id, ot.supplier_credit.c.currency,
                                     ot.supplier_credit.c.total).where(
            ot.supplier_credit.c.company_id == ctx.company_id,
            ot.supplier_credit.c.bill_id.in_(chosen))).mappings():
        if r["bill_id"] not in bills:
            continue
        value = _books(ctx, to_decimal(r["total"]), r["currency"], bills[r["bill_id"]])
        out[r["bill_id"]] = out.get(r["bill_id"], ZERO) + value
    return out


def build_supplier_history(ctx: Ctx, inp) -> Result:
    """One row for each supplier with an order, a bill or a payment that counts, by name: ordered (the totals of
    the orders not cancelled), billed (the submitted bills, never an opening bill, less their supplier credits)
    and paid (every payment to the supplier that stands, and every delivery paid at once that stands, whatever
    it paid). Two lines of their own say how much of it paid old bills and how much paid deliveries without a
    bill. A supplier with deliveries that are still owed and have no bill gets one more line: how many, and what
    is still owed on them; such a supplier is on the list even with nothing else. The report has no period."""
    _today_only(ctx, inp)
    supplier = _supplier(ctx, inp)
    po = ot.purchase_order
    q = select(po.c.supplier_id, po.c.total).where(po.c.company_id == ctx.company_id, po.c.status != "cancelled")
    bq = select(purchase_bill.c.id, purchase_bill.c.supplier_id, purchase_bill.c.total,
                purchase_bill.c.functional_total).where(
        purchase_bill.c.company_id == ctx.company_id, purchase_bill.c.status == "submitted",
        purchase_bill.c.opening.is_(False))
    if supplier is not None:
        q = q.where(po.c.supplier_id == supplier["id"])
        bq = bq.where(purchase_bill.c.supplier_id == supplier["id"])
    ordered: dict[str, Decimal] = {}
    for supplier_id, total in ctx.conn.execute(q).all():
        ordered[supplier_id] = ordered.get(supplier_id, ZERO) + to_decimal(total)
    bills = {r["id"]: dict(r) for r in ctx.conn.execute(bq).mappings()}
    chosen = bq.with_only_columns(purchase_bill.c.id)  # the same bills as a subquery, not one parameter each
    credits = _credits_by_bill(ctx, bills, chosen)
    billed: dict[str, Decimal] = {}
    for bill_id, bill in bills.items():
        sid = bill["supplier_id"]
        billed[sid] = billed.get(sid, ZERO) + to_decimal(bill["functional_total"]) - credits.get(bill_id, ZERO)
    paid, on_old, on_deliveries = _paid_split(ctx, supplier["id"] if supplier is not None else None)
    unbilled = deliveries_without_a_bill(ctx, supplier["id"] if supplier is not None else None)
    names = _names(ctx)
    ids = sorted(set(ordered) | set(billed) | {sid for sid, value in paid.items() if value} | set(unbilled),
                 key=lambda sid: (names.get(sid, sid).casefold(), sid))
    sh = Shown(ctx.currency)
    head = "Purchases by supplier" + (f" for {supplier['name']}" if supplier is not None else "")
    text = [f"{head}: {len(ids)} supplier{'s' if len(ids) != 1 else ''}" + ("." if ids else "; none.")]
    rows, shown = [], []
    for at, sid in enumerate(ids):
        name = names.get(sid, sid)
        values = (ordered.get(sid, ZERO), billed.get(sid, ZERO), paid.get(sid, ZERO))
        row = {"supplier": name, "ordered": _money(values[0], ctx.currency),
               "billed": _money(values[1], ctx.currency), "paid": _money(values[2], ctx.currency)}
        parts = [(key, label, on.get(sid, ZERO)) for key, label, on in (
            ("paid_on_old_bills", "on old bills", on_old), ("paid_on_deliveries", "on deliveries without a bill",
                                                            on_deliveries))]
        for key, _, value in parts:
            if value:
                row[key] = _money(value, ctx.currency)
        count, owed = unbilled.get(sid, (0, ZERO))
        if count:
            row["deliveries_without_a_bill"] = count
            row["owed_on_deliveries"] = _money(owed, ctx.currency)
        rows.append(row)
        if at < TEXT_ROWS:
            shown += [sh.amount(values[0], "ordered", name), sh.amount(values[1], "billed", name),
                      sh.amount(values[2], "paid", name)]
            text.append(f"  {name}: ordered {shown[-3]}, billed {shown[-2]}, paid {shown[-1]}")
            for key, label, value in parts:
                if value:
                    shown.append(sh.amount(value, "paid", f"{name} {label}"))
                    text.append(f"    of it {shown[-1]} {label}")
            if count:
                shown.append(sh.amount(owed, "outstanding", f"{name} on deliveries without a bill"))
                text.append(f"    and {count} {'delivery' if count == 1 else 'deliveries'} without a bill, "
                            f"{shown[-1]} still owed")
    tail = _tail(len(ids), TEXT_ROWS)
    if tail:
        text.append(tail)
    data = {"report": SUPPLIER_HISTORY, "count": len(rows), "rows": rows}
    return Result("\n".join(text), data, shown, sh.amounts)


# ---------------------------------------------------------------- received not billed

def build_received_not_billed(ctx: Ctx, inp) -> Result:
    """Each stock order line whose 2300 rest is not zero, by order and line, of one supplier or one order when
    named. The rest is the progress module's: the received value less returns, less the bills' clearing, plus
    the credits' clearing. Every order counts, whatever its status, so with no filter the total equals the
    balance of 2300 Stock Received Not Billed: order receipts and their returns credit and debit it, bills
    clear it and credits put the clearing back, line by line. A stock receipt with no order, or a journal on
    2300, is no order line's and stays out of the report."""
    _today_only(ctx, inp)
    supplier = _supplier(ctx, inp)
    said = getattr(inp, "order", None)
    if said:
        order = pg.find_order(ctx, said)
        orders = [order] if supplier is None or order["supplier_id"] == supplier["id"] else []
    else:
        orders = sorted(_orders(ctx, supplier), key=lambda o: o["number"])
    rows = []
    for order in orders:
        for entry in pg.line_progress(ctx, order["id"]):
            if entry["rest"] != 0:
                rows.append({"order": order["number"], "line": entry["line_no"], "item": entry["item"],
                             "received": entry["received"], "billed": entry["billed"], "rest": entry["rest"]})
    total = sum((r["rest"] for r in rows), ZERO)
    sh = Shown(ctx.currency)
    head = "Received not billed" + (f" from {supplier['name']}" if supplier is not None else "") + (
        f" on {orders[0]['number']}" if said and orders else "")
    shown = [sh.amount(total, "rest")]
    if not rows:
        text = f"{head}: none; {shown[0]} {ctx.currency} waits for a bill."
    else:
        lines = [f"{head}: {len(rows)} line{'s' if len(rows) != 1 else ''}, {shown[0]} {ctx.currency} "
                 "waits for a bill."]
        for r in rows[:TEXT_ROWS]:
            of = f"{r['order']} line {r['line']}"
            shown.append(sh.amount(r["rest"], "rest", of))
            lines.append(f"  {of} {r['item']}: received {fmt_qty(r['received'])}, billed {fmt_qty(r['billed'])}, "
                         f"rest {shown[-1]}")
        tail = _tail(len(rows), TEXT_ROWS)
        if tail:
            lines.append(tail)
        text = "\n".join(lines)
    data = {"report": RECEIVED_NOT_BILLED, "count": len(rows), "total": _money(total, ctx.currency),
            "rows": [{"order": r["order"], "line": r["line"], "item": r["item"],
                      "received": fmt_qty(r["received"]), "billed": fmt_qty(r["billed"]),
                      "rest": _money(r["rest"], ctx.currency)} for r in rows]}
    return Result(text, data, shown, sh.amounts)


REPORTS = [
    Report(OPEN_ORDERS, "Open purchase orders", build_open_orders),
    Report(ORDER_STATUS, "Purchase order status", build_order_status),
    Report(SUPPLIER_HISTORY, "Purchases by supplier: ordered, billed, paid", build_supplier_history),
    Report(RECEIVED_NOT_BILLED, "Received not billed", build_received_not_billed),
]
