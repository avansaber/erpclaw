"""The received not billed balance of one purchase order line, and its closing step.

The order line is the unit of account of the received not billed account. Its figures:

- N, NV: units accepted on standing receipts less returns, and their value.
- B, C: units on submitted bills less credits, and what they cleared, plus the closing rows. A draft counts for
  nothing until it is submitted.
- u = N - B, and O = NV - C: what is still open in the account for this line.

A bill line clears, for the units that are in, the worth of the units it takes: its own receipt line first, then
the oldest open ones, each unit of a receipt line at its value over its accepted units. The line that takes the last
open units clears exactly O. Units that are not in yet clear at the order line's net rate. A result below zero is
stored as 0; the closing row has the rest.

After every event that touches an order line (a receipt, a bill, a supplier return, a supplier credit, and the
cancel of a bill or of a receipt): when u is 0 and O is not, O goes to price variance. That closing amount is a
voucher of its own: one row here, and a posting under the row's own id. When its document is cancelled, an opposite
row turns it back, and the ledger reverses the row's posting.

`figures`, `takes`, `taken`, `clears`, `changed` and `closing` are pure: figures in, figures out. `read`, `planned`,
`settle` and `turn_back` read and write the books.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal, localcontext

from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, new_id, now
from erpclaw_core.declarations import PostingType
from erpclaw_core.money import MINOR_UNITS, fmt, quantize, to_decimal

from . import order_tables as ot
from .tables import purchase_bill, purchase_bill_line

ZERO = Decimal(0)
VOUCHER = "purchase_line_settlement"
REVERSAL = VOUCHER + ":reversal"
STOCK_RECEIVED_ROLE = "stock_received_not_billed"
VARIANCE_ROLE = "purchase_price_variance"
ROUNDING_UNITS = 5


@dataclass(frozen=True)
class ReceiptRow:
    """One receipt line of a standing receipt, oldest first: accepted units and value, and what returns took."""

    id: str
    accepted: Decimal
    value: Decimal
    returned: Decimal = ZERO
    returned_value: Decimal = ZERO


@dataclass(frozen=True)
class BillRow:
    """One goods line of a submitted bill: its receipt line, if named, its units and what it cleared, net of
    credits. A credit or a cancel can be given as a row below zero."""

    receipt_line_id: str | None
    quantity: Decimal
    cleared: Decimal


@dataclass(frozen=True)
class LineRows:
    """The rows of one order line that its balance is made of."""

    receipts: tuple = ()
    bills: tuple = ()
    settled: Decimal = ZERO


@dataclass(frozen=True)
class Figures:
    n: Decimal
    nv: Decimal
    b: Decimal
    c: Decimal

    @property
    def u(self) -> Decimal:
        return self.n - self.b

    @property
    def o(self) -> Decimal:
        return self.nv - self.c


def figures(rows: LineRows) -> Figures:
    """N, NV, B and C of one order line from its rows."""
    n = sum((r.accepted - r.returned for r in rows.receipts), ZERO)
    nv = sum((r.value - r.returned_value for r in rows.receipts), ZERO)
    b = sum((x.quantity for x in rows.bills), ZERO)
    c = sum((x.cleared for x in rows.bills), ZERO) + rows.settled
    return Figures(n, nv, b, c)


def takes(rows: LineRows) -> dict[str, Decimal]:
    """How many units of each receipt line the bills have taken: the units that name it, up to what it still holds,
    then the rest of the billed units on the oldest receipt lines with room."""
    named: dict[str, Decimal] = {}
    for x in rows.bills:
        if x.receipt_line_id is not None:
            named[x.receipt_line_id] = named.get(x.receipt_line_id, ZERO) + x.quantity
    out = {r.id: max(min(named.get(r.id, ZERO), r.accepted - r.returned), ZERO) for r in rows.receipts}
    left = sum((x.quantity for x in rows.bills), ZERO) - sum(out.values(), ZERO)
    for r in rows.receipts:
        if left <= 0:
            break
        more = min(left, r.accepted - r.returned - out[r.id])
        if more > 0:
            out[r.id] += more
            left -= more
    return out


def taken(rows: LineRows) -> Decimal:
    """The exact worth of the received units the bills have taken, each unit at its receipt line's value over its
    accepted units. Not rounded."""
    took = takes(rows)
    with localcontext() as context:
        context.prec = 60
        return sum((took[r.id] * r.value / r.accepted for r in rows.receipts if r.accepted > 0), ZERO)


def changed(rows: LineRows, *, receipts: tuple = (), bills: tuple = (), returned: dict | None = None,
            dropped: tuple = (), settled: Decimal = ZERO) -> LineRows:
    """The rows after an event: receipt lines and bill rows added, returns on receipt lines (id to units and
    value), receipt lines dropped by a cancel, and closing rows added or turned back."""
    back = returned or {}
    kept = []
    for r in rows.receipts:
        if r.id in dropped:
            continue
        if r.id in back:
            qty, value = back[r.id]
            r = replace(r, returned=r.returned + to_decimal(qty), returned_value=r.returned_value + to_decimal(value))
        kept.append(r)
    return LineRows(tuple(kept) + tuple(receipts), tuple(rows.bills) + tuple(bills), rows.settled + settled)


def clears(rows: LineRows, receipt_line_id: str | None, quantity: Decimal, rate: Decimal, currency: str,
           worth=None) -> Decimal:
    """What one bill line clears, after the rows (which hold the earlier lines of the same bill). Units not in yet
    clear at `worth` of their quantity (the order's price less the taxes this bill claims), else at the rate."""
    qty = to_decimal(quantity)
    now_ = figures(rows)
    here = min(qty, max(now_.u, ZERO))
    out = ZERO
    if here > 0 and here == now_.u:
        out = now_.o
    elif here > 0:
        after = changed(rows, bills=(BillRow(receipt_line_id, qty, ZERO),))
        out = quantize(taken(after), currency) - quantize(taken(rows), currency)
    if qty > here and worth is not None:
        out += worth(qty - here)
    elif qty > here:
        out += price_of(qty - here, rate, currency)
    out = quantize(out, currency)
    return out if out > 0 else quantize(ZERO, currency)


def price_of(quantity: Decimal, rate: Decimal, currency: str) -> Decimal:
    """Units at the order line's net rate, rounded once."""
    with localcontext() as context:
        context.prec = 60
        return quantize(to_decimal(quantity) * to_decimal(rate), currency)


def first_free(rows: LineRows) -> str | None:
    """The oldest receipt line with units that no bill has taken, by the count of `takes`; None when all are
    taken."""
    took = takes(rows)
    for r in rows.receipts:
        if r.accepted - r.returned > took[r.id]:
            return r.id
    return None


def ahead_value(*, own: Decimal, price: Decimal, ahead: Decimal, figures_: Figures, other: list,
                currency: str) -> Decimal:
    """The value of `ahead` units that were billed before they came, when standing bill lines with units left
    claim another tax in the price than the order line has now (`other`: their (amount, untaxed) pairs): the lower
    of their normal value `own` and what the bills cleared for them, never below the share of their price that
    the most taxed of those lines leaves. With no such line: the normal value."""
    if not other:
        return own
    with localcontext() as context:
        context.prec = 60
        low = min([own] + [quantize(price * base / amount, currency) for amount, base in other if amount > 0])
        u, o = figures_.u, figures_.o
        cleared = -o if ahead == -u else quantize(-o * ahead / -u, currency)
    return min(max(cleared, low), own)


def closing(rows: LineRows) -> Decimal:
    """The closing amount of an order line: O when all its received units are billed and O is not 0.00, else 0."""
    now_ = figures(rows)
    if now_.u != 0 or now_.o == 0:
        return ZERO
    return now_.o


# ---------------------------------------------------------------------------------------------- reading the books

def stock_lines(ctx: Ctx, order_line_ids) -> dict[str, dict]:
    """The order lines named whose item is a stock item, by id."""
    ids = [i for i in dict.fromkeys(order_line_ids) if i]
    if not ids:
        return {}
    lines = {r["id"]: dict(r) for r in ctx.conn.execute(select(ot.purchase_order_line).where(
        ot.purchase_order_line.c.company_id == ctx.company_id,
        ot.purchase_order_line.c.id.in_(ids))).mappings()}
    kinds = dict(ctx.conn.execute(select(m.item.c.id, m.item.c.kind).where(
        m.item.c.company_id == ctx.company_id,
        m.item.c.id.in_({ln["item_id"] for ln in lines.values()}))).all()) if lines else {}
    return {i: ln for i, ln in lines.items() if kinds.get(ln["item_id"]) == "stock"}


def read(ctx: Ctx, order_line_ids) -> dict[str, LineRows]:
    """The rows of each stock order line named, from the books as they stand. Other lines have none."""
    lines = stock_lines(ctx, order_line_ids)
    out = {i: LineRows() for i in dict.fromkeys(order_line_ids) if i}
    if not lines:
        return out
    ids = list(lines)
    rl, rc = ot.purchase_receipt_line, ot.purchase_receipt
    receipt_rows = [dict(r) for r in ctx.conn.execute(
        select(rl, rc.c.receipt_date, rc.c.number).join(
            rc, (rc.c.company_id == rl.c.company_id) & (rc.c.id == rl.c.receipt_id)).where(
            rl.c.company_id == ctx.company_id, rl.c.order_line_id.in_(ids),
            rc.c.status != "cancelled")).mappings()]
    receipt_rows.sort(key=lambda r: (str(r["receipt_date"]), str(r["number"]), r["line_no"] or 0))
    back: dict[str, list] = {}
    if receipt_rows:
        for r in ctx.conn.execute(select(ot.purchase_return_line).where(
                ot.purchase_return_line.c.company_id == ctx.company_id,
                ot.purchase_return_line.c.receipt_line_id.in_([x["id"] for x in receipt_rows]))).mappings():
            slot = back.setdefault(r["receipt_line_id"], [ZERO, ZERO])
            slot[0] += to_decimal(r["quantity"])
            slot[1] += to_decimal(r["value"])
    bill_rows = [dict(r) for r in ctx.conn.execute(select(purchase_bill_line).join(
        purchase_bill, (purchase_bill.c.company_id == purchase_bill_line.c.company_id)
        & (purchase_bill.c.id == purchase_bill_line.c.bill_id)).where(
        purchase_bill_line.c.company_id == ctx.company_id, purchase_bill_line.c.order_line_id.in_(ids),
        purchase_bill.c.status == "submitted")).mappings()]
    credited: dict[str, list] = {}
    if bill_rows:
        for r in ctx.conn.execute(select(ot.supplier_credit_line).where(
                ot.supplier_credit_line.c.company_id == ctx.company_id,
                ot.supplier_credit_line.c.bill_line_id.in_([b["id"] for b in bill_rows]))).mappings():
            slot = credited.setdefault(r["bill_line_id"], [ZERO, ZERO])
            slot[0] += to_decimal(r["quantity"])
            slot[1] += to_decimal(r["clearing"] or 0)
    settled: dict[str, Decimal] = {}
    for r in ctx.conn.execute(select(ot.purchase_line_settlement.c.order_line_id,
                                     ot.purchase_line_settlement.c.amount).where(
            ot.purchase_line_settlement.c.company_id == ctx.company_id,
            ot.purchase_line_settlement.c.order_line_id.in_(ids))).all():
        settled[r[0]] = settled.get(r[0], ZERO) + to_decimal(r[1])
    for i in ids:
        receipts = tuple(ReceiptRow(r["id"], to_decimal(r["accepted"]), to_decimal(r["amount"]),
                                    *back.get(r["id"], (ZERO, ZERO)))
                         for r in receipt_rows if r["order_line_id"] == i)
        bills = tuple(BillRow(b["receipt_line_id"],
                              to_decimal(b["quantity"] or 0) - credited.get(b["id"], (ZERO, ZERO))[0],
                              to_decimal(b["cleared"] or 0) - credited.get(b["id"], (ZERO, ZERO))[1])
                      for b in bill_rows if b["order_line_id"] == i)
        out[i] = LineRows(receipts, bills, settled.get(i, ZERO))
    return out


def standing_rows(ctx: Ctx, source_type: str, source_id: str) -> list[dict]:
    """The closing rows a document made that no opposite row has turned back yet."""
    table = ot.purchase_line_settlement
    rows = [dict(r) for r in ctx.conn.execute(select(table).where(
        table.c.company_id == ctx.company_id, table.c.source_type == source_type,
        table.c.source_id == source_id)).mappings()]
    if not rows:
        return []
    gone = {r[0] for r in ctx.conn.execute(select(table.c.reverses_id).where(
        table.c.company_id == ctx.company_id, table.c.reverses_id.in_([r["id"] for r in rows]))).all()}
    return sorted((r for r in rows if r["id"] not in gone), key=lambda r: (str(r["created_at"]), r["id"]))


def settled_back(ctx: Ctx, source_type: str, source_id: str) -> dict[str, Decimal]:
    """What turning back a document's closing rows takes off each order line's settled sum."""
    out: dict[str, Decimal] = {}
    for r in standing_rows(ctx, source_type, source_id):
        out[r["order_line_id"]] = out.get(r["order_line_id"], ZERO) - to_decimal(r["amount"])
    return out


# ---------------------------------------------------------------------------------------------- the card and the books

@dataclass(frozen=True)
class Closing:
    """One closing amount an event makes: the order line, its words, and the amount (above zero = the received not
    billed account is debited, price variance credited)."""

    order_line_id: str
    order_number: str
    line_no: int
    amount: Decimal
    tags: dict = field(default_factory=dict)


def _order_line_names(ctx: Ctx, order_line_ids) -> dict[str, tuple[str, int, str | None]]:
    ids = list(order_line_ids)
    if not ids:
        return {}
    ol, po = ot.purchase_order_line, ot.purchase_order
    return {r["id"]: (r["number"], r["line_no"], r["dimension_set_id"]) for r in ctx.conn.execute(
        select(ol.c.id, ol.c.line_no, ol.c.dimension_set_id, po.c.number).join(
            po, (po.c.company_id == ol.c.company_id) & (po.c.id == ol.c.order_id)).where(
            ol.c.company_id == ctx.company_id, ol.c.id.in_(ids))).mappings()}


def closings_of(ctx: Ctx, after: dict[str, LineRows]) -> list[Closing]:
    """The closing amount of each order line, given its rows after the event."""
    amounts = {i: closing(rows) for i, rows in after.items()}
    amounts = {i: a for i, a in amounts.items() if a != 0}
    if not amounts:
        return []
    from .bill_goods import tags_for_set

    names = _order_line_names(ctx, amounts)
    out = []
    for i, amount in amounts.items():
        number, line_no, set_id = names[i]
        out.append(Closing(i, number, line_no, amount, tags_for_set(ctx, set_id)))
    return sorted(out, key=lambda c: (c.order_number, c.line_no))


def _legs(ctx: Ctx, amount: Decimal, tags: dict) -> tuple[list, dict, dict]:
    received = ledger.account_by_type(ctx, STOCK_RECEIVED_ROLE)
    variance = ledger.account_by_type(ctx, VARIANCE_ROLE)
    mapping = dict(tags) or None
    if amount > 0:
        legs = [ledger.Line(received["id"], debit=amount), ledger.Line(variance["id"], credit=amount,
                                                                        dimensions=mapping)]
    else:
        legs = [ledger.Line(variance["id"], debit=-amount, dimensions=mapping),
                ledger.Line(received["id"], credit=-amount)]
    return legs, received, variance


def words(item: Closing, currency: str) -> tuple[str, str]:
    """The card row of one closing amount: up to five smallest units it is rounding, above that a rest."""
    unit = Decimal(1).scaleb(-MINOR_UNITS.get(currency, 2))
    shown = fmt(abs(item.amount), currency)
    where = f"{item.order_number} line {item.line_no}"
    if abs(item.amount) <= unit * ROUNDING_UNITS:
        return "Rounding", f"Rounding on {where}: {shown} to Purchase Price Variance"
    return "Rest", (f"Rest of {where}: {shown} to Purchase Price Variance, because the bills cleared another "
                    "amount than the goods received were worth")


def planned(ctx: Ctx, when: date, after: dict[str, LineRows], rows: set | None = None) -> list[Closing]:
    """The closing amounts of an event for its card: each one checked as the ledger would check its posting, and its
    accounts and order line added to the read set."""
    out = closings_of(ctx, after)
    for item in out:
        legs, received, variance = _legs(ctx, item.amount, item.tags)
        ledger.check_post(ctx, when, VOUCHER, None, legs)
        if rows is not None:
            rows.update({("account", received["id"]), ("account", variance["id"]),
                         ("purchase_order_line", item.order_line_id)})
    return out


def show(sh, items: list[Closing], currency: str) -> None:
    """The card rows of an event's closing amounts."""
    for item in items:
        label, text = words(item, currency)
        sh.line(label, text)


def _write(ctx: Ctx, *, order_line_id: str, source_type: str, source_id: str, amount: Decimal, when: date,
           reverses_id: str | None = None) -> str:
    row_id = new_id()
    ctx.conn.execute(ot.purchase_line_settlement.insert().values(
        id=row_id, company_id=ctx.company_id, order_line_id=order_line_id, source_type=source_type,
        source_id=source_id, amount=quantize(amount, ctx.currency), currency=ctx.currency, posting_date=when,
        reverses_id=reverses_id, created_at=now()))
    return row_id


def settle(ctx: Ctx, order_line_ids, source_type: str, source_id: str, when: date) -> list[Closing]:
    """After an event's own rows and posting: a closing row and its posting for each order line it touched whose
    received units are all billed with something still open. Read from the books as they stand now."""
    out = closings_of(ctx, read(ctx, order_line_ids))
    for item in out:
        row_id = _write(ctx, order_line_id=item.order_line_id, source_type=source_type, source_id=source_id,
                        amount=item.amount, when=when)
        legs, _received, _variance = _legs(ctx, item.amount, item.tags)
        from .bills import post_closing

        post_closing(ctx, when, VOUCHER, row_id, legs)
    return out


def turn_back(ctx: Ctx, source_type: str, source_id: str, when: date) -> list[str]:
    """The cancel of a document: an opposite row for each closing row it made that stands, and the reversal of that
    row's posting. Returns the order lines it touched."""
    touched = []
    for r in standing_rows(ctx, source_type, source_id):
        _write(ctx, order_line_id=r["order_line_id"], source_type=source_type + ":reversal", source_id=source_id,
               amount=-to_decimal(r["amount"]), when=when, reverses_id=r["id"])
        from .bills import reverse_closing

        reverse_closing(ctx, VOUCHER, r["id"], when)
        touched.append(r["order_line_id"])
    return touched


def check_back(ctx: Ctx, rows, when: date, read_set: set | None = None) -> None:
    """The card of a cancel: each closing row it turns back, its posting checked as the ledger would check the
    reversal on the cancel's date (the date, frozen accounts and tags), and the posting and its accounts added to the
    read set."""
    for r in rows:
        posting = ledger.posting_for_voucher(ctx, VOUCHER, r["id"])
        mirror = ledger.check_reverse(ctx, posting["id"], when)
        if read_set is not None:
            read_set.add(("posting", posting["id"]))
            read_set.update(("account", leg.account_id) for leg in mirror)


def after_cancel(ctx: Ctx, source_type: str, source_id: str, order_line_ids, *, bill_lines=(),
                 receipt_line_ids=()) -> dict[str, LineRows]:
    """The rows of each order line after a cancel: the document's bill lines or receipt lines gone, and its
    standing closing rows turned back."""
    after = read(ctx, order_line_ids)
    back = settled_back(ctx, source_type, source_id)
    gone: dict[str, list] = {}
    for line in bill_lines:
        if line.get("order_line_id") is None or line.get("quantity") is None:
            continue
        gone.setdefault(line["order_line_id"], []).append(
            BillRow(line.get("receipt_line_id"), -to_decimal(line["quantity"]), -to_decimal(line.get("cleared") or 0)))
    for i, rows in after.items():
        if rows == LineRows():
            continue
        after[i] = changed(rows, bills=tuple(gone.get(i, ())), dropped=tuple(receipt_line_ids),
                           settled=back.get(i, ZERO))
    return after


def show_back(sh, ctx: Ctx, rows: list[dict], currency: str) -> None:
    """The card rows of the closing amounts a cancel turns back."""
    names = _order_line_names(ctx, {r["order_line_id"] for r in rows})
    for r in rows:
        number, line_no, _set = names[r["order_line_id"]]
        sh.line("Turned back", f"The closing amount of {number} line {line_no}: "
                               f"{fmt(abs(to_decimal(r['amount'])), currency)} back from Purchase Price Variance")


DECLARES = {
    "voucher_types": [VOUCHER],
    "posting_types": {VOUCHER: PostingType(
        moves="protected", label="a closing amount of an order line",
        undo=("It goes back by itself when its document is cancelled. One that a cancel made stays until the "
              "order line moves again"))},
}
