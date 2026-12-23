"""Profit and loss on a cash basis: the sums of income and expense leaves when money moved.

The income and expense lines of an invoice or a bill count by the share paid in books money, on each payment's
date, and come off again on the date a payment is reversed: each line counts share_of(line, paid by the end, the
document's books total) less share_of(line, paid by the day before the start, total), so a fully paid document
gives exactly its own lines and no cent moves between periods. Credit notes, discounts, write-offs and supplier
credits count nothing, because they move no money: the paid share already stops short of the total. Cost of
goods sold and every other posting count on their own date, as on the accrual basis. A landed cost follows the
payment of the bill it names.

The cash basis cannot show the wages of an imported pay run: the run owes them on liability accounts, and their
payment, on any date, touches no expense account. So no figure is shown while the books hold a standing pay run
(one that no reversal takes back), whatever the period, nor for a period that holds an income or expense line of a
pay run or of its reversal. When every pay run is reversed, a period is also refused that holds an entry (not a run,
not its reversal) that takes an amount off a liability account where a reversed run owed wages, or puts an amount on
such an account from a bank or cash account: the ledger cannot tell whether that entry paid the run's wages. An entry
that books a cost on such an account, an opening balance, an entry with its reversal when the period holds both, and
an entry more than 92 days before the first pay date of a reversed run on that account are not refused. The guard
reads the ledger only and never changes a figure.

Every posting type has one rule in CASH_RULES; a posting of a type with no rule is refused by name, never
guessed. Read with SELECT only.
"""
from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import case, select

from erpclaw_core import models as m
from erpclaw_core import document_numbers
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.money import share_of, to_decimal
from erpclaw_core.payable_tables import supplier_payable, supplier_payment, supplier_payment_allocation
from erpclaw_core.plugins import call_service

from erpclaw_reports import shared
from erpclaw_reports.builders.aged_payables import _posted, _undone

SHARE, DATED, NOTHING, NO_PAY_RUN = "share", "dated", "nothing", "no_pay_run"
PAY_RUN = "payroll_run"
REVERSAL = ":reversal"
ZERO = Decimal("0")
CALLER = "reports"
GUARD_DAYS = 92  # an entry further before the first pay date of a reversed run on an account is not asked about
MONEY_TYPES = ("bank", "cash")


def _both(voucher_type: str, rule: str) -> dict[str, str]:
    """A type and its reversal under one rule."""
    return {voucher_type: rule, voucher_type + REVERSAL: rule}


# One rule for each posting type and its reversal. "share": its income and expense lines count by the paid share
# of its document; "dated": they count on the posting's date; "nothing": they never count on a cash basis;
# "no_pay_run": the report is refused.
CASH_RULES: dict[str, str] = {
    "sales_invoice": SHARE,
    "sales_invoice:reversal": NOTHING,  # a cancel, refused while a payment stands
    **_both("sales_payment", DATED),  # realised exchange lines; the payment moves each invoice's paid amount
    **_both("sales_credit_note", NOTHING),
    **_both("sales_discount", NOTHING),
    **_both("sales_write_off", NOTHING),
    **_both("sales_refund", DATED),
    **_both("sales_delivery", DATED),
    **_both("sales_return", DATED),
    "supplier_bill": SHARE,
    "supplier_bill:reversal": NOTHING,  # a cancel, refused while a payment stands
    **_both("supplier_payment", DATED),
    **_both("supplier_credit", NOTHING),
    **_both("supplier_expense", DATED),  # paid from a bank account on its date
    **_both("stock_landed_cost", SHARE),  # follows the payment of the bill it names
    **_both("stock_receipt", DATED),
    **_both("stock_opening", DATED),
    **_both("stock_count", DATED),
    **_both("stock_write_off", DATED),
    **_both("stock_move", DATED),
    **_both("stock_goods_received", DATED),
    **_both("purchase_receipt", DATED),
    **_both("purchase_return", DATED),
    **_both("purchase_line_settlement", DATED),  # the last cents of an order line, on the event's date
    **_both("provider_fee", DATED),  # the provider took the money
    **_both("provider_chargeback", DATED),
    **_both("journal", DATED),
    **_both("transfer", DATED),
    **_both("tax_payment", DATED),
    **_both("mfg_completion", DATED),
    **_both("mfg_kit_build", DATED),  # components into a kit on its date: no money moves
    **_both("mfg_kit_unbuild", DATED),
    **_both("maint_visit_issue", DATED),
    **_both("asset_depreciation", DATED),  # no money moves
    **_both("asset_disposal", DATED),
    **_both(PAY_RUN, NO_PAY_RUN),  # owes wages on liability accounts: no money moves at the import
    **_both("pos_rounding", DATED),  # on a sale or a return paid at the counter
    **_both("pos_session_close", DATED),  # cash counted over or short in the drawer
    **_both("opening", DATED),
    **_both("year_end_close", NOTHING),  # left out as on the accrual basis
    **_both("currency_revaluation", NOTHING),  # an unrealised exchange difference: no money moved
    **_both("currency_revaluation_undo", NOTHING),
}

# Types whose lines on the cost of goods sold count on their own date whatever the rule of the rest.
COST_ON_ITS_DATE = frozenset({"sales_invoice", "sales_invoice:reversal",
                              "sales_credit_note", "sales_credit_note:reversal"})
COST_OF_GOODS_SOLD = "cost_of_goods_sold"


@dataclass
class CashSums:
    sums: dict[str, tuple[Decimal, Decimal]]  # per leaf, as shared.leaf_sums gives them
    opening_paid: bool  # a payment on an invoice or bill from earlier books moved in the period


def _app_off(name: str) -> Refusal:
    return Refusal(f"Profit and loss on a cash basis needs the {name} app, which is off in these books. "
                   "Nothing was changed.", "plugin_not_enabled", plugin=name)


def _any_posting(ctx: Ctx, voucher_type: str) -> bool:
    p = m.posting
    return ctx.conn.execute(select(p.c.id).where(
        p.c.company_id == ctx.company_id, p.c.voucher_type == voucher_type).limit(1)).first() is not None


def _lines(ctx: Ctx, ids: list[str], targets: dict[str, str], where) -> list:
    """Ledger lines on the given leaves and on every account merged into one of them, with their posting's type,
    voucher, date and kind. A merged account's line comes keyed by the leaf it ends on (`shared.merge_targets`)."""
    le, p = m.ledger_entry, m.posting
    account = case(targets, value=le.c.account_id, else_=le.c.account_id) if targets else le.c.account_id
    return list(ctx.conn.execute(
        select(account.label("account_id"), le.c.functional_debit, le.c.functional_credit, p.c.voucher_type,
               p.c.voucher_id, p.c.posting_date)
        .join(p, p.c.id == le.c.posting_id)
        .where(le.c.company_id == ctx.company_id, le.c.account_id.in_(shared.with_merged(ids, targets)),
               *where)).all())


def _net(row) -> Decimal:
    return to_decimal(row.functional_debit) - to_decimal(row.functional_credit)


def _invoices(ctx: Ctx, start: dt.date, end: dt.date) -> list[dict]:
    """The invoices whose paid amount changed in the window, from the sales app."""
    try:
        return call_service(ctx, "reports", "sales.paid_on_invoices",
                            {"start": start.isoformat(), "end": end.isoformat()})["rows"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
    if _any_posting(ctx, "sales_invoice"):
        raise _app_off("sales")
    return []


def _bill_paid(ctx: Ctx, day: dt.date) -> dict[str, Decimal]:
    """Per supplier bill, the books amount of the supplier payments posted and not reversed by the day."""
    payment_ids = list(ctx.conn.execute(select(supplier_payment.c.id).where(
        supplier_payment.c.company_id == ctx.company_id, supplier_payment.c.posting_date <= day)).scalars())
    posted, undone = _posted(ctx, "supplier_payment", day), _undone(ctx, "supplier_payment", day)
    live = {pid for pid in payment_ids if pid in posted and pid not in undone}
    if not live:
        return {}
    sp, alloc, payment = supplier_payable, supplier_payment_allocation, supplier_payment
    out: dict[str, Decimal] = {}
    # Joined to the payments of the day, not one parameter for each payment; the standing ones count.
    paid_q = select(alloc.c.payment_id, sp.c.source_id, alloc.c.functional_amount).select_from(alloc.join(
        sp, (sp.c.company_id == alloc.c.company_id) & (sp.c.id == alloc.c.payable_id)).join(
        payment, (payment.c.company_id == alloc.c.company_id) & (payment.c.id == alloc.c.payment_id))).where(
        alloc.c.company_id == ctx.company_id, payment.c.posting_date <= day, sp.c.source_type == "supplier_bill")
    for r in ctx.conn.execute(paid_q).mappings():
        if r["payment_id"] in live:
            out[r["source_id"]] = out.get(r["source_id"], ZERO) + to_decimal(r["functional_amount"])
    return out


def _bills(ctx: Ctx) -> dict[str, dict]:
    """Every supplier bill's number, books total and whether it came from earlier books, from its payable
    items."""
    sp = supplier_payable
    out: dict[str, dict] = {}
    for r in ctx.conn.execute(select(sp.c.source_id, sp.c.source_number, sp.c.functional_amount,
                                     sp.c.old_reference, sp.c.posting_date).where(
            sp.c.company_id == ctx.company_id, sp.c.source_type == "supplier_bill")).mappings():
        bill = out.setdefault(r["source_id"], {"number": r["source_number"], "total": ZERO, "opening": False,
                                               "posting_date": r["posting_date"]})
        bill["total"] += to_decimal(r["functional_amount"])
        bill["opening"] = bill["opening"] or r["old_reference"] is not None
    return out


def _landed_costs(ctx: Ctx, numbers: list[str]) -> dict[str, str] | None:
    """Per landed cost voucher id, the bill number it names; None when the stock app is off or not here."""
    found: dict[str, str] = {}
    for number in numbers:
        try:
            ids = call_service(ctx, "reports", "stock.landed_costs_of_bill", {"bill": number})["ids"]
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
            return None
        for voucher_id in ids:
            found[voucher_id] = number
    return found


def _unknown(voucher_types) -> None:
    unknown = sorted({vt for vt in voucher_types if vt not in CASH_RULES})
    if unknown:
        named = ", ".join(unknown)
        raise Refusal(f"Profit and loss on a cash basis has no rule for postings of type {named}, which an app "
                      "posted on an income or expense account. Ask for the accrual basis instead. "
                      "Nothing was changed.", "cash_basis_unknown_posting", types=unknown)


def _pay_run_stands(ctx: Ctx) -> bool:
    """Whether the books hold a pay run, of any date, that no reversal takes back."""
    return bool(_posted(ctx, PAY_RUN, dt.date.max) - _undone(ctx, PAY_RUN, dt.date.max))


def _pay_run_refusal() -> Refusal:
    return Refusal("The books hold an imported pay run, and the cash basis cannot show its wages. Use the accrual "
                   "basis. Nothing was changed.", "cash_basis_pay_run")


def _wage_accounts(ctx: Ctx, targets: dict) -> dict[str, dt.date]:
    """Per live liability account where a pay run owed wages (a credit on it), the date of the first such run.
    Merged accounts are seen as the account they end on."""
    le, p, a = m.ledger_entry, m.posting, m.account
    first: dict[str, dt.date] = {}
    for row in ctx.conn.execute(
            select(le.c.account_id, le.c.functional_credit, p.c.posting_date)
            .join(p, p.c.id == le.c.posting_id).join(a, a.c.id == le.c.account_id)
            .where(le.c.company_id == ctx.company_id, p.c.voucher_type == PAY_RUN, a.c.root_type == "liability")).all():
        if to_decimal(row.functional_credit) > 0:
            live = targets.get(row.account_id, row.account_id)
            first[live] = min(first.get(live, row.posting_date), row.posting_date)
    return first


def _guard_refusal(ctx: Ctx, voucher_type: str, voucher_id: str, day: dt.date, account: dict) -> Refusal:
    base = voucher_type.removesuffix(REVERSAL)
    numbers, _ = document_numbers.numbers_and_off(ctx, CALLER, {(base, voucher_id)})
    name = numbers.get((base, voucher_id))
    if name is None:
        try:
            uuid.UUID(voucher_id)
        except ValueError:
            name = voucher_id  # a journal, transfer or tax payment posts under its own number
        else:
            name = f"{base} {voucher_id[:8]}"
    return Refusal(f"{name} of {day.isoformat()} is on {account['number']} {account['name']}, where a pay run that "
                   "is now reversed owed wages. The cash basis cannot tell if it paid them. If it did, import the "
                   "run again and link the payment. For this period, use the accrual basis. Nothing was changed.",
                   "cash_basis_pay_run")


def _pay_run_guard(ctx: Ctx, targets: dict, start: dt.date, end: dt.date) -> None:
    """Every pay run is reversed: refuse a period that holds an entry (no run, no reversal of a run) that takes an
    amount off a liability account where a reversed run owed wages, or puts an amount on it from a bank or cash
    account. Not refused: an entry that books a cost there, an opening balance, an entry and its reversal when the
    period holds both, an entry more than GUARD_DAYS before the first pay date of a run on that account."""
    first = _wage_accounts(ctx, targets)
    if not first:
        return
    le, p, a = m.ledger_entry, m.posting, m.account
    other = p.alias("other")  # the posting this one reverses, or the one that reverses this one
    mirror = p.alias("mirror")
    wage_ids = shared.with_merged(sorted(first), targets)
    on_wages = select(le.c.posting_id).where(le.c.company_id == ctx.company_id, le.c.account_id.in_(wage_ids))
    rows = ctx.conn.execute(
        select(p.c.id.label("posting_id"), p.c.seq, p.c.posting_date, p.c.voucher_type, p.c.voucher_id,
               le.c.account_id, le.c.functional_debit, le.c.functional_credit, a.c.account_type,
               other.c.posting_date.label("reverses_date"), mirror.c.posting_date.label("reversed_date"))
        .select_from(le.join(p, p.c.id == le.c.posting_id).join(a, a.c.id == le.c.account_id)
                     .outerjoin(other, other.c.id == p.c.reverses_posting_id)
                     .outerjoin(mirror, mirror.c.reverses_posting_id == p.c.id))
        .where(le.c.company_id == ctx.company_id, p.c.posting_date >= start, p.c.posting_date <= end,
               p.c.voucher_type.not_in([PAY_RUN, PAY_RUN + REVERSAL]), p.c.id.in_(on_wages))
        .order_by(p.c.posting_date, p.c.seq, le.c.line_no)).all()
    entries: dict[str, list] = {}
    for row in rows:
        entries.setdefault(row.posting_id, []).append(row)
    for lines in entries.values():
        head = lines[0]
        net: dict[str, Decimal] = {}
        money_in = False
        for row in lines:
            debit, credit = to_decimal(row.functional_debit), to_decimal(row.functional_credit)
            live = targets.get(row.account_id, row.account_id)
            if live in first:
                net[live] = net.get(live, ZERO) + credit - debit
            money_in = money_in or (row.account_type in MONEY_TYPES and debit > 0)
        on = {acct: v for acct, v in net.items() if v and head.posting_date >= first[acct] - dt.timedelta(GUARD_DAYS)}
        if not on:
            continue
        partner = head.reverses_date if head.reverses_date is not None else head.reversed_date
        if partner is not None and start <= partner <= end:
            continue
        took = [acct for acct, v in on.items() if v < 0]
        if not took and (head.voucher_type.removesuffix(REVERSAL) == "opening" or not money_in):
            continue
        accounts = {x["id"]: x for x in shared.load_all_accounts(ctx)}
        named = min((accounts[acct] for acct in (took or on)), key=lambda x: x["number"])
        raise _guard_refusal(ctx, head.voucher_type, head.voucher_id, head.posting_date, named)


def cash_sums(ctx: Ctx, accounts: list[dict], start: dt.date, end: dt.date) -> CashSums:
    """The cash-basis sums of the income and expense leaves among `accounts` over the window."""
    if _pay_run_stands(ctx):
        raise _pay_run_refusal()
    leaves = [a for a in accounts if not a["is_group"]]
    ids = [a["id"] for a in leaves]
    out: dict[str, Decimal] = {aid: ZERO for aid in ids}
    if not ids:
        return CashSums({}, False)
    cost = {a["id"] for a in leaves if a.get("account_type") == COST_OF_GOODS_SOLD}
    targets = shared.merge_targets(ctx)  # a merge keeps the role, so a merged line keyed by its leaf keeps its rule
    p = m.posting
    before = start - dt.timedelta(days=1)

    # The lines dated in the window: a type with no rule is refused by name before anything is summed.
    dated = _lines(ctx, ids, targets, [p.c.posting_date >= start, p.c.posting_date <= end])
    _unknown(row.voucher_type for row in dated)
    if any(CASH_RULES[row.voucher_type] == NO_PAY_RUN for row in dated):  # a reversed run: never half of it
        raise _pay_run_refusal()
    _pay_run_guard(ctx, targets, start, end)
    landed_in_window = False
    for row in dated:
        rule = CASH_RULES[row.voucher_type]
        if rule == DATED or (row.account_id in cost and row.voucher_type in COST_ON_ITS_DATE):
            out[row.account_id] += _net(row)
        elif row.voucher_type.startswith("stock_landed_cost"):
            landed_in_window = True

    opening_paid = False

    def share(lines, done: Decimal, whole: Decimal, taken: Decimal, skip_cost: bool) -> None:
        for row in lines:
            if skip_cost and row.account_id in cost:
                continue
            net = _net(row)
            first = share_of(net, taken, whole, 0, ctx.currency)
            out[row.account_id] += share_of(net, done, whole, first, ctx.currency)

    # Invoices: each income and expense line of the invoice's own posting, at any date, by the paid share.
    for inv in _invoices(ctx, start, end):
        total = to_decimal(inv["functional_total"])
        opening_paid = opening_paid or inv["opening"]
        if total == 0:
            continue
        lines = _lines(ctx, ids, targets, [p.c.voucher_type == "sales_invoice", p.c.voucher_id == inv["invoice_id"]])
        share(lines, to_decimal(inv["paid_by_end"]), total, to_decimal(inv["paid_before"]), True)

    # Bills: the core's payable items and supplier payments, read as aged payables reads them.
    paid_before, paid_by_end = _bill_paid(ctx, before), _bill_paid(ctx, end)
    changed = sorted(bid for bid in set(paid_before) | set(paid_by_end)
                     if paid_before.get(bid, ZERO) != paid_by_end.get(bid, ZERO))
    bills = _bills(ctx) if changed or _any_posting(ctx, "stock_landed_cost") else {}
    for bid in changed:
        bill = bills.get(bid)
        if bill is None:
            continue
        opening_paid = opening_paid or bill["opening"]
        if bill["total"] == 0:
            continue
        lines = _lines(ctx, ids, targets, [p.c.voucher_type == "supplier_bill", p.c.voucher_id == bid])
        share(lines, paid_by_end.get(bid, ZERO), bill["total"], paid_before.get(bid, ZERO), False)

    # Landed costs: those of a bill whose paid amount changed in the window, and those dated in it.
    if changed or landed_in_window:
        wanted = set(changed) if not landed_in_window else {
            bid for bid, bill in bills.items() if bill["posting_date"] <= end}
        numbers = sorted({bills[bid]["number"] for bid in wanted if bid in bills})
        landed = _landed_costs(ctx, numbers) if numbers else {}
        if landed is None:
            if _any_posting(ctx, "stock_landed_cost"):
                raise _app_off("stock")
            landed = {}
        by_number = {bill["number"]: (bid, bill) for bid, bill in bills.items()}
        for voucher_id, number in sorted(landed.items()):
            bid, bill = by_number[number]
            if bill["total"] == 0:
                continue
            done, taken = paid_by_end.get(bid, ZERO), paid_before.get(bid, ZERO)
            for row in _lines(ctx, ids, targets, [
                    p.c.voucher_type.in_(["stock_landed_cost", "stock_landed_cost:reversal"]),
                    p.c.voucher_id == voucher_id, p.c.posting_date <= end]):
                net = _net(row)
                value = share_of(net, done, bill["total"], 0, ctx.currency)
                if row.posting_date < start:
                    value -= share_of(net, taken, bill["total"], 0, ctx.currency)
                out[row.account_id] += value
    return CashSums({aid: (value, ZERO) for aid, value in out.items()}, opening_paid)
