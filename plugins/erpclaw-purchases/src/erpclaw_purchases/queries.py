"""List supplier bills with what is still owed: the purchases-owned read.

Statuses are computed at read time from the bill row joined to its
supplier_payable row, mirroring the sales list. Money is summed as exact
decimals at the currency scale.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core import payables
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Contract, Input, Result, Shown
from erpclaw_core.masters import find_supplier
from erpclaw_core.money import quantize
from erpclaw_core.payable_tables import supplier_payable

from . import tables as t

NAME = "list_bills"
VOUCHER = "supplier_bill"


class ListBills(Input):
    supplier: str | None = Field(default=None, max_length=200,
                                 description="Supplier name, if the owner named one.")
    status: Literal["open", "overdue", "paid", "draft", "cancelled", "all"] = Field(
        default="open", description="One of open, overdue, paid, draft, cancelled, all; default open. Open means submitted and not fully paid.")


LABELS = {"open": "Open bills", "overdue": "Overdue bills", "paid": "Paid bills",
          "draft": "Draft bills", "cancelled": "Cancelled bills", "all": "All bills"}


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


def _bill_currency(bill: dict, books: str) -> str:
    return bill.get("currency") or books


def _left_out_tail(drafts: int, cancelled: int) -> str:
    """The 'not counted' tail: drafts and cancelled bills stay out of every total."""
    if drafts and cancelled:
        d = f"{drafts} draft bill{'s' if drafts != 1 else ''}"
        c = f"{cancelled} cancelled bill{'s' if cancelled != 1 else ''}"
        return f" ({d} and {c} not counted)."
    if drafts:
        return f" ({drafts} draft bill{'s' if drafts != 1 else ''} not counted)."
    if cancelled:
        return f" ({cancelled} cancelled bill{'s' if cancelled != 1 else ''} not counted)."
    return "."


def _bill_status(bill: dict, outstanding: Decimal, today: date, currency: str) -> tuple[str, Decimal]:
    """One bill's status at read time, first match wins: draft, cancelled, paid, overdue, partly paid, unpaid.

    Outstanding is the sum of all the bill's open items, passed in by the list read."""
    if bill["status"] == "draft":
        return "draft", quantize(Decimal(0), currency)
    if bill["status"] == "cancelled":
        return "cancelled", quantize(Decimal(0), currency)
    total = bill["total"]
    due = bill["due_date"]
    if outstanding == 0:
        return "paid", outstanding
    if due < today:
        return "overdue", outstanding
    if outstanding < total:
        return "partly paid", outstanding
    return "unpaid", outstanding


def deliveries_without_a_bill(ctx: Ctx, supplier_id: str | None = None) -> dict[str, tuple[int, Decimal]]:
    """For each supplier: how many deliveries are still owed with no bill that took them over, and what they come
    to in the books currency. They are owed too, and the list of bills does not show them. One supplier when
    named; a supplier with none is not in the answer."""
    q = select(supplier_payable).where(
        supplier_payable.c.company_id == ctx.company_id, supplier_payable.c.source_type == payables.DELIVERY,
        supplier_payable.c.status == "open",
        supplier_payable.c.source_number.not_in(select(t.purchase_bill.c.number).where(
            t.purchase_bill.c.company_id == ctx.company_id)))
    if supplier_id is not None:
        q = q.where(supplier_payable.c.supplier_id == supplier_id)
    found: dict[str, tuple[int, Decimal]] = {}
    for r in ctx.conn.execute(q).mappings():
        owed = Decimal(str(r["functional_outstanding"]))
        if owed != 0:
            count, total = found.get(r["supplier_id"], (0, Decimal(0)))
            found[r["supplier_id"]] = (count + 1, total + owed)
    return found


def list_bills(ctx: Ctx, inp: ListBills) -> Result:
    """The list of bills, and when it is of open or all bills, one more line for the deliveries that are still
    owed and that no bill has taken over."""
    out = _list_bills(ctx, inp)
    if inp.status not in ("open", "all"):
        return out
    supplier_id = find_supplier(ctx, inp.supplier)["id"] if inp.supplier is not None else None
    found = deliveries_without_a_bill(ctx, supplier_id).values()
    count, owed = sum((n for n, _ in found), 0), sum((v for _, v in found), Decimal(0))
    if not count:
        return out
    shown = Shown(ctx.currency)
    words = "delivery" if count == 1 else "deliveries"
    line = f"and {count} {words} without a bill, {_money(shown, owed, 'outstanding')}"
    return Result(f"{out.text}\n{line}", {**out.data, "deliveries_without_a_bill": count},
                  out.figures, [*out.amounts, *shown.amounts])


def _list_bills(ctx: Ctx, inp: ListBills) -> Result:
    who, supplier_name, supplier_id = "", None, None
    if inp.supplier is not None:
        supplier = find_supplier(ctx, inp.supplier)
        supplier_id = supplier["id"]
        supplier_name = supplier["name"]
        who = f" for {supplier_name}"
    label = LABELS[inp.status]
    q = select(t.purchase_bill, m.party.c.name.label("supplier")).join(
        m.party, (m.party.c.id == t.purchase_bill.c.supplier_id)
        & (m.party.c.company_id == t.purchase_bill.c.company_id)).where(
        t.purchase_bill.c.company_id == ctx.company_id)
    if supplier_id is not None:
        q = q.where(t.purchase_bill.c.supplier_id == supplier_id)
    rows = [dict(r) for r in ctx.conn.execute(q).mappings()]
    total_bills = ctx.conn.execute(select(t.purchase_bill.c.id).where(
        t.purchase_bill.c.company_id == ctx.company_id).limit(1)).first()
    if total_bills is None:
        return Result("There are no bills yet.", {"count": 0, "supplier_name": supplier_name})
    pay_q = select(supplier_payable).where(
        supplier_payable.c.company_id == ctx.company_id,
        supplier_payable.c.source_type == VOUCHER)
    if supplier_id is not None:
        pay_q = pay_q.where(supplier_payable.c.supplier_id == supplier_id)
    pay_by_bill = {r["source_id"]: dict(r) for r in ctx.conn.execute(pay_q).mappings()}
    taken_q = select(supplier_payable).where(
        supplier_payable.c.company_id == ctx.company_id,
        supplier_payable.c.source_type == payables.DELIVERY,
        # the listed bills' numbers, by a subquery: the books can hold more bills than a statement has parameters
        supplier_payable.c.source_number.in_(select(t.purchase_bill.c.number).where(
            t.purchase_bill.c.company_id == ctx.company_id)))
    if supplier_id is not None:
        taken_q = taken_q.where(supplier_payable.c.supplier_id == supplier_id)
    taken_by_bill: dict[str, list[dict]] = {}
    for row in ctx.conn.execute(taken_q).mappings():
        taken_by_bill.setdefault(row["source_number"], []).append(dict(row))
    computed = []
    for r in rows:
        bill_item = pay_by_bill.get(r["id"])
        taken = taken_by_bill.get(r["number"], [])
        if bill_item is None and not taken:
            outstanding = r["total"]
        else:
            outstanding = Decimal(0)
            if bill_item is not None and bill_item["status"] == "open":
                outstanding += bill_item["outstanding"]
            for item in taken:
                if item["status"] == "open":
                    outstanding += item["outstanding"]
        status, outstanding = _bill_status(r, outstanding, ctx.today,
                                           _bill_currency(r, ctx.currency))
        computed.append({**r, "computed": status, "outstanding": outstanding})
    if inp.status == "open":
        filtered = [r for r in computed if r["computed"] in ("unpaid", "overdue", "partly paid")]
    elif inp.status == "overdue":
        filtered = [r for r in computed if r["computed"] == "overdue"]
    elif inp.status == "paid":
        filtered = [r for r in computed if r["computed"] == "paid"]
    elif inp.status == "draft":
        filtered = [r for r in computed if r["computed"] == "draft"]
    elif inp.status == "cancelled":
        filtered = [r for r in computed if r["computed"] == "cancelled"]
    else:
        filtered = list(computed)
    if not filtered:
        return Result(f"{label}{who}: none.", {"count": 0, "supplier_name": supplier_name})
    order = {"overdue": 0, "unpaid": 1, "partly paid": 1, "paid": 2, "draft": 3, "cancelled": 3}
    def _key(r):
        group = order[r["computed"]]
        when = r["due_date"] if group <= 1 else r["bill_date"]
        return (group, when, r["number"])
    filtered.sort(key=_key)
    more = len(filtered) > 50
    shown = filtered[:50]
    counted = [r for r in filtered if r["computed"] not in ("draft", "cancelled")]
    groups: dict[str, dict[str, Decimal]] = {}
    for r in counted:
        g = groups.setdefault(_bill_currency(r, ctx.currency),
                              {"total": Decimal("0"), "owed": Decimal("0"), "overdue": Decimal("0")})
        g["total"] += r["total"]
        g["owed"] += r["outstanding"]
        if r["computed"] == "overdue":
            g["overdue"] += r["outstanding"]
    drafts = sum(1 for r in filtered if r["computed"] == "draft")
    cancelled = sum(1 for r in filtered if r["computed"] == "cancelled")
    tail_left = _left_out_tail(drafts, cancelled)
    home_only = len(groups) == 1 and next(iter(groups)) == ctx.currency
    sh, figures = Shown(ctx.currency), []
    head_amounts: list = []
    if not counted:
        head_total = ("None of them is submitted, so nothing is owed on them"
                      if drafts else "Nothing is owed on them")
        lines = [f"{label}{who}: {len(shown)}"
                 f"{' (first 50 shown; ask for one supplier to narrow it)' if more else ''}. "
                 + head_total
                 + tail_left]
    elif home_only:
        total = groups[ctx.currency]["total"]
        outstanding = groups[ctx.currency]["owed"]
        overdue = groups[ctx.currency]["overdue"]
        total_text = _money(sh, total, "total")
        owed_text = _money(sh, outstanding, "outstanding")
        figures = [total_text, owed_text]
        head_total = f"Submitted bills total {total_text}, still owed {owed_text}"
        if overdue > 0:
            overdue_text = _money(sh, overdue, "outstanding")
            figures.append(overdue_text)
            head_total += f", {overdue_text} of it overdue"
        lines = [f"{label}{who}: {len(shown)}"
                 f"{' (first 50 shown; ask for one supplier to narrow it)' if more else ''}. "
                 + head_total
                 + tail_left]
        head_amounts = list(sh.amounts)
    else:
        sentences = []
        for ccy in sorted(groups):
            s = Shown(ccy)
            g = groups[ccy]
            total_text = _money(s, g["total"], "total")
            owed_text = _money(s, g["owed"], "outstanding")
            figures += [total_text, owed_text]
            sentence = f"Submitted bills total {total_text}, still owed {owed_text}"
            if g["overdue"] > 0:
                overdue_text = _money(s, g["overdue"], "outstanding")
                figures.append(overdue_text)
                sentence += f", {overdue_text} of it overdue"
            sentences.append(sentence)
            head_amounts.extend(s.amounts)
        first = (f"{label}{who}: {len(shown)}"
                 f"{' (first 50 shown; ask for one supplier to narrow it)' if more else ''}. "
                 + sentences[0])
        lines = [first, *sentences[1:]]
        lines[-1] += tail_left
        lines[:-1] = [h + "." for h in lines[:-1]]
    row_amounts: list = []
    for r in shown:
        rs = Shown(_bill_currency(r, ctx.currency))
        shown_total = rs.amount(r["total"], "invoice_total", r["number"])
        shown_owed = rs.amount(r["outstanding"], "invoice_outstanding", r["number"])
        row_amounts.extend(rs.amounts)
        display = "OVERDUE" if r["computed"] == "overdue" else r["computed"]
        lines.append(f"  {r['number']}  {r['bill_date']:%d %b %Y}  {r['supplier']:<18}  "
                     f"{shown_total:>12}  "
                     f"outstanding {shown_owed:>10}  {display}")
    return Result("\n".join(lines), {"count": len(shown), "supplier_name": supplier_name},
                  figures, head_amounts + row_amounts)


def run(ctx: Ctx, inp: ListBills) -> Result:
    return list_bills(ctx, inp)


CONTRACT = Contract(NAME, "purchases", "read",
    "List supplier bills (bills that suppliers sent): numbers, bill dates, suppliers, totals and "
    "what is still owed. For how late each bill is, use get_report aged_payables.",
    ListBills, run=run,
    amounts=("total", "outstanding", "invoice_total", "invoice_outstanding"))
