"""Profit and loss on a cash basis: one view of the whole ledger, by the money that came in or went out for each
account.

For an evening, the view reads the documents that stand on it. A period is the evening of its last day less the
evening before its first day, so a posting of a day changes no report of the days before it, an act and its undo
on one day give back the old figures, and two periods side by side add up to the whole.

Money is the bank, cash, card clearing and credit card accounts. A dated posting counts each line on its own
account, on its own day: its lines on money are the change of money, its lines on the receivable account are the
customers' money, its lines on the payable account the money paid to suppliers. An invoice and a bill are shared
documents: what is paid on one (never more than it owes after its credit notes and discounts) is shared over its
lines as they stand after them, in the order of its posting, with one running total, income to its accounts and
tax to the tax accounts. What no invoice uses of the customers' money is money paid ahead: it counts as income,
on no account yet. Money above what an invoice owes keeps the split of the credit notes that made it, the newest
first: their tax stays on the tax account, a credited deposit stays on its debt account, and below zero the money
comes off their lines. A deposit counts on its debt account until a final invoice takes it; the final makes the
deposit's paid money income on its own day. Old invoices and old bills from earlier books count on the day they are
paid when the owner says that the earlier books were on the cash basis: on the income and cost account that the answer
names, without the tax inside that item; a bill for goods or machines, and the tax inside an item, are named and
left out. With the answer no, or no answer, the money on old items is named and left out. A bill uses at most what it
owes; the rest is named "Paid to suppliers, on no bill".

Income and cost accounts are the profit; every other account is left out by name, with its total. So the change
of money equals the profit plus every amount left out, to the cent; a difference is shown, never hidden.

Wages count when they are paid (cash_wages): a payment says what it paid, a pay run, old wages, wages booked by
hand or more than was owed, and its wage lines become that cost, old wages, or a named amount. While a part of a
payment has no answer, the report refuses and names it.

Every posting type has one rule in CASH_RULES; a posting of a type with no rule is refused by name, never
guessed. Read with SELECT only.
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import and_, select

from erpclaw_core import models as m
from erpclaw_core import earlier_books
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.money import share_of, to_decimal
from erpclaw_core.payable_tables import supplier_payable, supplier_payment, supplier_payment_allocation
from erpclaw_core.plugins import call_service, is_enabled

from erpclaw_reports import cash_wages, shared
from erpclaw_reports.builders.aged_payables import _posted, _undone

SHARE, DATED, NOTHING, WAGES = "share", "dated", "nothing", "wages"
PAY_RUN = "payroll_run"
REVERSAL = ":reversal"
ZERO = Decimal("0")
CALLER = "reports"
CASH_TYPES = ("bank", "cash", "provider_clearing", "credit_card")  # money in the view; a card is money below zero
GOODS_TYPES = ("cost_of_goods_sold", "stock")  # an invoice's or credit note's lines here count on their own day
CHUNK = 500  # ids in one statement

# Named amounts that stand on no account of their own.
OLD_INVOICES = "Old invoices"
OLD_BILLS = "Old bills"
OLD_TAX = "Sales tax inside old invoices"
OLD_BILLS_TAX = "Tax inside old bills"
OLD_BILLS_LEFT = "Old bills for goods or machines"
NO_BILL = "Paid to suppliers, on no bill"
OPENING_SIDE = "Opening balance, the other side of its income and costs"


def _both(voucher_type: str, rule: str) -> dict[str, str]:
    """A type and its reversal under one rule."""
    return {voucher_type: rule, voucher_type + REVERSAL: rule}


# One rule for each posting type and its reversal. "share": its lines count by what is paid on its document;
# "dated": its lines count on the posting's date; "nothing": its lines are not read (a credit note, a discount
# and a cancel are read through their invoice, a supplier credit through its bill); "wages": its lines on money
# count on its date, the rest as the wages are paid (cash_wages).
CASH_RULES: dict[str, str] = {
    "sales_invoice": SHARE,
    "sales_invoice:reversal": NOTHING,  # a cancel: the invoice no longer stands from its day
    **_both("sales_payment", DATED),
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
    **_both("stock_landed_cost_moved", DATED),  # stock against cost of goods in a freight undo, on its own day
    **_both("stock_receipt", DATED),
    **_both("stock_opening", DATED),
    **_both("stock_count", DATED),
    **_both("stock_write_off", DATED),
    **_both("stock_move", DATED),
    **_both("stock_goods_received", DATED),  # shared instead when the goods are owed as a payable item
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
    **_both(PAY_RUN, WAGES),  # owes wages on liability accounts: they count as they are paid
    **_both("pos_rounding", DATED),  # on a sale or a return paid at the counter
    **_both("pos_session_close", DATED),  # cash counted over or short in the drawer
    **_both("opening", DATED),  # only its income and cost lines: its balances are no money movement
    **_both("year_end_close", NOTHING),  # left out as on the accrual basis
    **_both("currency_revaluation", NOTHING),  # an unrealised exchange difference: no money moved
    **_both("currency_revaluation_undo", NOTHING),
}

# Types whose lines on the cost of goods sold and on stock count on their own date, whatever the rule of the rest.
COST_ON_ITS_DATE = frozenset({"sales_invoice", "sales_invoice:reversal",
                              "sales_credit_note", "sales_credit_note:reversal"})
COST_OF_GOODS_SOLD = "cost_of_goods_sold"


@dataclass
class LeftOut:
    """An amount the profit leaves out: an account (with its number) or a named amount (no number)."""
    number: str | None
    name: str
    amount: Decimal

    @property
    def label(self) -> str:
        return f"{self.number} {self.name}" if self.number else self.name


@dataclass
class CashView:
    sums: dict[str, tuple[Decimal, Decimal]]  # per income and expense leaf, as shared.leaf_sums gives them
    money_ahead: Decimal  # customers' money that no invoice used: income on no account yet
    ahead_of_notes: Decimal  # the part of it that credit notes made, net of their tax
    left_out: list[LeftOut]  # every other account and named amount, largest first
    money_change: Decimal  # the change of bank, cash, card and clearing accounts
    difference: Decimal  # the change of money less the profit and every amount left out: 0.00 when all is told
    opening_paid: bool  # a payment on an invoice or bill brought in from earlier books moved in the period
    taxed: bool  # these books charge sales tax: the tax app is on
    old_invoices: Decimal = ZERO  # the money that came in on old invoices in the period
    old_bills: Decimal = ZERO  # the money that went out on old bills in the period
    old_invoices_counted: Decimal = ZERO  # of it, what counts as income by the answer yes (no tax, nothing left out)
    old_bills_counted: Decimal = ZERO  # of it, what counts as cost by the answer yes
    earlier: earlier_books.Answer | None = None  # the owner's answer about the earlier books, as it stands


def _app_off(name: str) -> Refusal:
    return Refusal(f"Profit and loss on a cash basis needs the {name} app, which is off in these books. "
                   "Nothing was changed.", "plugin_not_enabled", plugin=name)


def _any_posting(ctx: Ctx, voucher_type: str) -> bool:
    p = m.posting
    return ctx.conn.execute(select(p.c.id).where(
        p.c.company_id == ctx.company_id, p.c.voucher_type == voucher_type).limit(1)).first() is not None


def _shares(amounts: list[Decimal], part: Decimal, whole: Decimal, currency: str) -> list[Decimal]:
    """The amounts' part/whole shares with one running total, so they add up to `part` exactly."""
    out, run, before = [], ZERO, ZERO
    for amount in amounts:
        run += amount
        now = share_of(run, part, whole, ZERO, currency)
        out.append(now - before)
        before = now
    return out


def _chunks(ids: list[str]):
    for k in range(0, len(ids), CHUNK):
        yield ids[k:k + CHUNK]


def _date(value) -> dt.date | None:
    if value is None or isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(str(value))


def _stands(posted, undone, day: dt.date) -> bool:
    return _date(posted) <= day and (undone is None or _date(undone) > day)


@dataclass(frozen=True)
class _Old:
    """How an old item counts by the owner's answer: the live account its money counts on, the tax inside it (left
    out by name), or that it is left out whole. No answer, or the answer no, gives no `_Old`: its money is named and
    left out."""
    account: str
    tax: Decimal = ZERO
    left_out: bool = False


def _count_old(out: dict, paid: Decimal, total: Decimal, old: _Old | None, named: str, tax_named: str, sign: int,
               currency: str) -> Decimal:
    """Put the money paid on an old item (never more than it owes) where the answer says: `sign` is 1 for money in
    and -1 for money out. Returns what of it counts on the answer's account."""
    if old is None:
        out[named] += sign * paid
    elif old.left_out:
        out[OLD_BILLS_LEFT] += sign * paid
    else:
        tax = share_of(paid, old.tax, total, ZERO, currency) if old.tax and total else ZERO
        out[old.account] += sign * (paid - tax)
        if tax:
            out[tax_named] += sign * tax
        return paid - tax
    return ZERO


class _Books:
    """The accounts of the company, each read as the live account it ends on."""

    def __init__(self, ctx: Ctx):
        self.targets = shared.merge_targets(ctx)  # a merge keeps the role
        self.by_id = {a["id"]: a for a in shared.load_all_accounts(ctx)}
        self.earlier = earlier_books.earlier_books(ctx)  # the owner's answer about the earlier books, or None
        self.old_counted = {"sales": ZERO, "bills": ZERO}  # what old items count in the period, by the answer

    def old_item(self, side: str, item_id: str) -> _Old | None:
        """How an old invoice (side "sales") or an old bill (side "bills") counts, by the answer."""
        answer = self.earlier
        if answer is None or not answer.cash:
            return None
        if side == "sales":
            return _Old(self.live(answer.income_account_id), answer.taxes.get(item_id, ZERO))
        return _Old(self.live(answer.cost_account_id), answer.taxes.get(item_id, ZERO),
                    item_id in answer.left_out)

    def live(self, account_id: str) -> str:
        return self.targets.get(account_id, account_id)

    def kind(self, account_id: str) -> str:
        account = self.by_id[self.live(account_id)]
        if account.get("account_type") in CASH_TYPES:
            return "money"
        if account.get("account_type") in ("receivable", "payable"):
            return account["account_type"]
        if account.get("account_type") in GOODS_TYPES:
            return "goods"
        if account["root_type"] in ("income", "expense"):
            return "profit"
        return "other"


def _lines_of(ctx: Ctx, voucher_type: str, voucher_ids: list[str]) -> dict[str, list[tuple[str, Decimal]]]:
    """Per voucher id, the lines of its posting of exactly this type, as (account id, debit less credit), in the
    order of the posting."""
    le, p = m.ledger_entry, m.posting
    out: dict[str, list[tuple[str, Decimal]]] = {}
    for ids in _chunks(sorted(set(voucher_ids))):
        for row in ctx.conn.execute(select(
                p.c.voucher_id, le.c.account_id, le.c.functional_debit, le.c.functional_credit).join(
                p, p.c.id == le.c.posting_id).where(
                le.c.company_id == ctx.company_id, p.c.voucher_type == voucher_type,
                p.c.voucher_id.in_(ids)).order_by(p.c.voucher_id, le.c.line_no)).all():
            out.setdefault(row.voucher_id, []).append(
                (row.account_id, to_decimal(row.functional_debit) - to_decimal(row.functional_credit)))
    return out


def _invoices(ctx: Ctx, start: dt.date, end: dt.date) -> dict:
    """The invoices that changed in the window, with their documents, from the sales app."""
    try:
        return call_service(ctx, "reports", "sales.paid_on_invoices",
                            {"start": start.isoformat(), "end": end.isoformat()})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
    if _any_posting(ctx, "sales_invoice"):
        raise _app_off("sales")
    return {"rows": [], "opening": []}


# ---------------------------------------------------------------- customers

@dataclass
class _Note:
    posted: dt.date
    undone: dt.date | None
    entered: int
    total: Decimal
    nets: dict[str, Decimal]  # what it takes back, on the account of each invoice line it credits
    tax: dict[str, Decimal]  # its tax, by tax account
    less: Decimal  # the deposit lines it takes back


@dataclass
class _Sale:
    id: str
    posted: dt.date
    cancelled: dt.date | None
    total: Decimal
    opening: bool
    deposit: bool
    nets: dict[str, Decimal]  # its sales legs by account (a deposit: its debt account), credit less debit
    tax: dict[str, Decimal]
    less: Decimal  # what its deduction lines take off: the deposits' own amounts
    takes: list[str]  # the deposit invoices it takes off
    notes: list[_Note]
    discounts: list[tuple[dt.date, dt.date | None, Decimal]]
    paid: dict[str, Decimal]
    deposit_account: str | None = None
    old: _Old | None = None  # an old invoice, as the answer about the earlier books counts it


def _sale(books: _Books, row: dict, own_lines: list, note_lines: dict, currency: str) -> _Sale:
    """An invoice and its credit notes as accounts: what each posting put on each account, the receivable and the
    goods left out (the goods count on their own day)."""
    line_account = {ln["line_id"]: books.live(ln["account_id"]) for ln in row["lines"]}
    own = [books.live(ln["account_id"]) for ln in row["lines"] if not ln["deposit_invoice_id"]]
    deduction = {books.live(ln["account_id"]) for ln in row["lines"] if ln["deposit_invoice_id"]}
    nets: dict[str, Decimal] = {}
    tax: dict[str, Decimal] = {}
    less = ZERO
    for account_id, debit in own_lines:
        kind, account = books.kind(account_id), books.live(account_id)
        if kind in ("receivable", "goods"):
            continue
        if account in deduction and account not in own:
            less += debit
        elif account in own or kind == "profit":
            nets[account] = nets.get(account, ZERO) - debit
        else:
            tax[account] = tax.get(account, ZERO) - debit
    notes = []
    for n in row["credit_notes"]:
        goods = [cl for cl in n["lines"] if not cl["deposit_invoice_id"]]
        back = {line_account.get(cl["invoice_line_id"]) for cl in n["lines"] if cl["deposit_invoice_id"]}
        legs: dict[str, Decimal] = {}
        note_tax: dict[str, Decimal] = {}
        note_less = ZERO
        for account_id, debit in note_lines.get(n["credit_note_id"], []):
            kind, account = books.kind(account_id), books.live(account_id)
            if kind in ("receivable", "goods"):
                continue
            if account in back:
                note_less -= debit
            elif kind == "profit":
                legs[account] = legs.get(account, ZERO) + debit
            else:
                note_tax[account] = note_tax.get(account, ZERO) + debit
        note_nets: dict[str, Decimal] = {}
        for account, amount in legs.items():
            # a leg on its own account comes from the lines that name it; the goods' leg is sales returns
            mine = ([cl for cl in goods if cl["account_id"] and books.live(cl["account_id"]) == account]
                    or [cl for cl in goods if not cl["account_id"]])
            weights = [to_decimal(cl["amount"]) for cl in mine]
            whole = sum(weights, ZERO)
            if not whole:
                note_nets[account] = note_nets.get(account, ZERO) + amount
                continue
            for cl, part in zip(mine, _shares(weights, amount, whole, currency)):
                target = line_account.get(cl["invoice_line_id"], account)
                note_nets[target] = note_nets.get(target, ZERO) + part
        notes.append(_Note(_date(n["posting_date"]), _date(n["undone_on"]), n["entered"], to_decimal(n["total"]),
                           note_nets, note_tax, note_less))
    return _Sale(row["invoice_id"], _date(row["posting_date"]), _date(row["cancelled_on"]),
                 to_decimal(row["functional_total"]), row["opening"], row["deposit"], nets, tax, less,
                 [ln["deposit_invoice_id"] for ln in row["lines"] if ln["deposit_invoice_id"]], notes,
                 [(_date(d["posting_date"]), _date(d["undone_on"]), to_decimal(d["amount"])) for d in row["discounts"]],
                 {"before": to_decimal(row["paid_before"]), "end": to_decimal(row["paid_by_end"])},
                 own[0] if row["deposit"] and own else None)


@dataclass
class _Evening:
    """What the documents that stand on one evening put on each account, and what they used of the money."""
    out: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    used: Decimal = ZERO  # customers' money that invoices use
    kept: Decimal = ZERO  # money above what invoices owe that stays on an account (tax, a credited deposit)
    old: Decimal = ZERO  # money on old items
    counted: Decimal = ZERO  # of it, what counts on the accounts of the answer about the earlier books
    of_notes: Decimal = ZERO  # money ahead that credit notes made


def _sales_on(sales: list[_Sale], key: str, day: dt.date, currency: str) -> _Evening:
    """What the invoices used of the customers' money, on the evening of `day`."""
    ev = _Evening()
    deposit_paid: dict[str, tuple[str, Decimal]] = {}
    for s in sorted(sales, key=lambda s: not s.deposit):  # a deposit before the final that takes it
        if not _stands(s.posted, s.cancelled, day):
            continue
        paid = s.paid[key]
        if s.opening:
            x = min(paid, s.total)
            ev.counted += _count_old(ev.out, x, s.total, s.old, OLD_INVOICES, OLD_TAX, 1, currency)
            ev.old += x
            continue
        nets, tax, total = dict(s.nets), dict(s.tax), s.total
        notes = sorted((n for n in s.notes if _stands(n.posted, n.undone, day)), key=lambda n: (n.posted, n.entered))
        for n in notes:
            for account, x in n.nets.items():
                nets[account] = nets.get(account, ZERO) - x
            for account, x in n.tax.items():
                tax[account] = tax.get(account, ZERO) - x
            total -= n.total
        for posted, undone, amount in sorted(s.discounts, key=lambda d: d[0]):
            if not _stands(posted, undone, day):
                continue
            whole = sum(nets.values(), ZERO)
            if whole:
                nets = {a: v - c for (a, v), c in zip(nets.items(), _shares(list(nets.values()), amount, whole,
                                                                              currency))}
            total -= amount
        have = paid
        rest = have - max(ZERO, min(have, max(total, ZERO)))
        have -= rest
        for n in reversed(notes):  # above what is owed: the newest credit note first
            part = max(min(rest, n.total), -n.total)
            taxes = list(n.tax.items())
            split = _shares([n.total - sum(n.tax.values(), ZERO), *[x for _, x in taxes]], part, n.total, currency)
            net = split[0]
            for (account, _), x in zip(taxes, split[1:]):
                ev.out[account] += x
                ev.kept += x
            weights = list(n.nets.values())
            if s.deposit and s.deposit_account:  # a deposit to give back was never income
                ev.out[s.deposit_account] += net
                ev.kept += net
            elif part < 0 and sum(weights, ZERO):  # it went back for these lines
                for account, x in zip(n.nets, _shares(weights, net, sum(weights, ZERO), currency)):
                    ev.out[account] += x
                ev.kept += net
            elif part > 0:
                ev.of_notes += net
            rest -= part
        if rest < 0 < total:  # below zero, and no credit note explains it: over the lines
            have += rest
        ev.used += have
        if s.takes:
            whole = sum(nets.values(), ZERO)
            if whole > 0 and not any(n.less for n in notes):  # a credit note that took the deposit back: a debt
                got = ZERO
                for deposit in s.takes:
                    account, x = deposit_paid.pop(deposit, (None, ZERO))
                    if account is not None and x:
                        ev.out[account] -= x
                        got += x
                for account, x in zip(list(nets), _shares(list(nets.values()), got, whole, currency)):
                    ev.out[account] += x
                nets = {a: v - c for (a, v), c in zip(nets.items(), _shares(list(nets.values()), s.less, whole,
                                                                              currency))}
        if have and total:
            accounts = [*nets, *tax]
            got_each = _shares([*nets.values(), *tax.values()], have, total, currency)
            for account, x in zip(accounts, got_each):
                ev.out[account] += x
            if s.deposit and s.deposit_account and nets:
                deposit_paid[s.id] = (s.deposit_account, got_each[0])
    return ev


# ---------------------------------------------------------------- suppliers

@dataclass
class _Bill:
    id: str
    number: str
    source_type: str
    posted: dt.date
    undone: dt.date | None
    total: Decimal
    old: bool
    lines: dict[str, Decimal]  # debit less credit by account, the payable left out
    credits: list[tuple[dt.date, Decimal, list[tuple[str, Decimal]], Decimal]]  # day, part on it, lines, total
    paid: dict[str, Decimal]
    earlier: _Old | None = None  # an old bill, as the answer about the earlier books counts it


def _item_paid(ctx: Ctx, day: dt.date) -> dict[str, Decimal]:
    """Per payable item, the books amount of the supplier payments posted and not reversed by the day."""
    payment_ids = list(ctx.conn.execute(select(supplier_payment.c.id).where(
        supplier_payment.c.company_id == ctx.company_id, supplier_payment.c.posting_date <= day)).scalars())
    posted, undone = _posted(ctx, "supplier_payment", day), _undone(ctx, "supplier_payment", day)
    live = {pid for pid in payment_ids if pid in posted and pid not in undone}
    if not live:
        return {}
    alloc, payment = supplier_payment_allocation, supplier_payment
    out: dict[str, Decimal] = {}
    paid_q = select(alloc.c.payment_id, alloc.c.payable_id, alloc.c.functional_amount).select_from(alloc.join(
        payment, (payment.c.company_id == alloc.c.company_id) & (payment.c.id == alloc.c.payment_id))).where(
        alloc.c.company_id == ctx.company_id, payment.c.posting_date <= day)
    for r in ctx.conn.execute(paid_q).mappings():
        if r["payment_id"] in live:
            out[r["payable_id"]] = out.get(r["payable_id"], ZERO) + to_decimal(r["functional_amount"])
    return out


def _supplier_credits(ctx: Ctx, books: _Books, last: dt.date) -> dict[str, list]:
    """Per payable item, each supplier credit dated by `last` that took from it: its day, the part it took, the
    lines of its posting (the payable left out) and its total."""
    try:
        credits = call_service(ctx, CALLER, "purchases.supplier_credits", {"as_of": last.isoformat()})["credits"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return {}
    if not credits:
        return {}
    lines = _lines_of(ctx, "supplier_credit", [c["credit_id"] for c in credits if c.get("credit_id")])
    out: dict[str, list] = {}
    for credit in credits:
        own = [(books.live(a), d) for a, d in lines.get(credit.get("credit_id") or "", [])
               if books.kind(a) != "payable"]
        for taken in credit["taken"]:
            out.setdefault(taken["payable_id"], []).append(
                (_date(credit["credit_date"]), to_decimal(taken["amount"]), own, to_decimal(credit["total"])))
    return out


def _bills_on(bills: list[_Bill], key: str, day: dt.date, currency: str) -> _Evening:
    """Each bill uses at most what it owes after its supplier credits."""
    ev = _Evening()
    for b in bills:
        paid = b.paid[key]
        if b.old:
            x = min(paid, b.total)
            ev.counted += _count_old(ev.out, x, b.total, b.earlier, OLD_BILLS, OLD_BILLS_TAX, -1, currency)
            ev.old += x
            continue
        if not paid or not _stands(b.posted, b.undone, day):
            continue
        lines, total = dict(b.lines), b.total
        for when, part, credit_lines, credit_total in b.credits:
            if when > day or not credit_total:
                continue
            for (account, _), x in zip(credit_lines, _shares([d for _, d in credit_lines], part, credit_total,
                                                             currency)):
                lines[account] = lines.get(account, ZERO) + x
            total -= part
        have = min(paid, total)
        if not have:
            continue
        ev.used += have
        for account, x in zip(list(lines), _shares(list(lines.values()), have, total, currency)):
            ev.out[account] -= x
    return ev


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


def _landed_lines(ctx: Ctx, ids: list[str]) -> dict[str, list[tuple[dt.date, str, Decimal]]]:
    le, p = m.ledger_entry, m.posting
    out: dict[str, list] = {}
    for chunk in _chunks(sorted(set(ids))):
        for row in ctx.conn.execute(select(
                p.c.voucher_id, p.c.posting_date, le.c.account_id, le.c.functional_debit,
                le.c.functional_credit).join(p, p.c.id == le.c.posting_id).where(
                le.c.company_id == ctx.company_id,
                p.c.voucher_type.in_(["stock_landed_cost", "stock_landed_cost:reversal"]),
                p.c.voucher_id.in_(chunk)).order_by(p.c.posting_date, le.c.line_no)).all():
            out.setdefault(row.voucher_id, []).append(
                (row.posting_date, row.account_id,
                 to_decimal(row.functional_debit) - to_decimal(row.functional_credit)))
    return out


def _unknown(voucher_types) -> None:
    unknown = sorted({vt for vt in voucher_types if vt not in CASH_RULES})
    if unknown:
        named = ", ".join(unknown)
        raise Refusal(f"Profit and loss on a cash basis has no rule for postings of type {named}, which an app "
                      "posted in these books. Ask for the accrual basis instead. "
                      "Nothing was changed.", "cash_basis_unknown_posting", types=unknown)


def _dated(ctx: Ctx, books: _Books, start: dt.date, end: dt.date, skip: set[str], v: dict,
           wages: cash_wages.Wages | None = None) -> tuple:
    """The postings dated in the window, each line on its own account: (money, customers' money, money to
    suppliers, whether a landed cost is dated in the window). A pay run counts its lines on money only; the lines
    that the wage part counts as the wages are paid are not read here."""
    le, p = m.ledger_entry, m.posting
    rows = ctx.conn.execute(
        select(p.c.id.label("posting_id"), p.c.voucher_type, le.c.account_id, le.c.functional_debit,
               le.c.functional_credit)
        .join(p, p.c.id == le.c.posting_id)
        .where(le.c.company_id == ctx.company_id, p.c.posting_date >= start, p.c.posting_date <= end)
        .order_by(p.c.posting_date, p.c.seq, le.c.line_no)).all()
    _unknown(row.voucher_type for row in rows)
    postings: dict[str, list] = {}
    for row in rows:
        if wages is not None and _wage_part(books, wages, row):
            continue
        postings.setdefault(row.posting_id, []).append(row)
    money = pool = spool = ZERO
    landed = False
    for posting_id, lines in postings.items():
        voucher_type = lines[0].voucher_type
        rule, base = CASH_RULES[voucher_type], voucher_type.removesuffix(REVERSAL)
        if rule == WAGES:  # only its lines on money are left here
            rule = DATED
        if base == "stock_landed_cost":
            landed = True
        if rule != DATED or posting_id in skip:
            if voucher_type in COST_ON_ITS_DATE:
                for row in lines:
                    if books.kind(row.account_id) == "goods":
                        v[books.live(row.account_id)] -= _net(row)
            continue
        kinds = [books.kind(row.account_id) for row in lines]
        if base == "opening":  # its income and cost count; its balances move no money
            for row, kind in zip(lines, kinds):
                if books.by_id[books.live(row.account_id)]["root_type"] in ("income", "expense"):
                    v[books.live(row.account_id)] -= _net(row)
                    v[OPENING_SIDE] += _net(row)
            continue
        if base == "journal" and not any(kind in ("money", "receivable", "payable", "profit") or (
                kind == "goods" and books.by_id[books.live(row.account_id)]["root_type"] == "expense")
                for row, kind in zip(lines, kinds)):
            continue  # it moves no money and no profit
        for row, kind in zip(lines, kinds):
            net = _net(row)
            if kind == "money":
                money += net
            elif kind == "receivable":
                pool -= net
            elif kind == "payable":
                spool += net
            else:
                v[books.live(row.account_id)] -= net
    return money, pool, spool, landed


def _wage_part(books: _Books, wages: cash_wages.Wages, row) -> bool:
    """Whether the line is one that the wage part counts: a line of a pay run that is not on money, a line on a
    wage account of a payment or of what it paid, an income or cost line of wages that count as they are paid."""
    kind = books.kind(row.account_id)
    if row.voucher_type.removesuffix(REVERSAL) == PAY_RUN:
        return kind != "money"
    account = books.live(row.account_id)
    if row.posting_id in wages.lines_off and account in wages.wage:
        return True
    return row.posting_id in wages.cost_off and books.by_id[account]["root_type"] in ("income", "expense")


def _net(row) -> Decimal:
    return to_decimal(row.functional_debit) - to_decimal(row.functional_credit)


def _customers(ctx: Ctx, books: _Books, start: dt.date, end: dt.date, v: dict) -> tuple:
    """What invoices used, less what they used before; kept; old; money ahead of credit notes; whether an old item
    moved."""
    found = _invoices(ctx, start, end)
    rows = found["rows"]
    if not rows and not found.get("opening"):
        return ZERO, ZERO, ZERO, ZERO, False
    own = _lines_of(ctx, "sales_invoice", [r["invoice_id"] for r in rows])
    note_lines = _lines_of(ctx, "sales_credit_note",
                           [n["credit_note_id"] for r in rows for n in r["credit_notes"]])
    sales = [_sale(books, r, own.get(r["invoice_id"], []), note_lines, ctx.currency) for r in rows]
    for sale in sales:
        if sale.opening:
            sale.old = books.old_item("sales", sale.id)
    for r in found.get("opening", []):
        sales.append(_Sale(r["receivable_id"], dt.date.min, None, to_decimal(r["amount"]), True, False, {}, {},
                           ZERO, [], [], [], {"before": to_decimal(r["paid_before"]),
                                                "end": to_decimal(r["paid_by_end"])},
                           old=books.old_item("sales", r["receivable_id"])))
    was = _sales_on(sales, "before", start - dt.timedelta(days=1), ctx.currency)
    now = _sales_on(sales, "end", end, ctx.currency)
    for account in set(was.out) | set(now.out):
        v[account] += now.out[account] - was.out[account]
    books.old_counted["sales"] = now.counted - was.counted
    opening = any(s.opening and s.paid["before"] != s.paid["end"] for s in sales)
    return now.used - was.used, now.kept - was.kept, now.old - was.old, now.of_notes - was.of_notes, opening


def _suppliers(ctx: Ctx, books: _Books, start: dt.date, end: dt.date, landed_dated: bool, v: dict) -> tuple:
    """What bills used, less what they used before; old; whether an old bill moved."""
    before = start - dt.timedelta(days=1)
    last = max(before, end)
    sp = supplier_payable
    original, undo = m.posting.alias("item_posted"), m.posting.alias("item_undone")
    items = [dict(r) for r in ctx.conn.execute(select(
        sp.c.id, sp.c.source_type, sp.c.source_id, sp.c.source_number, sp.c.posting_id, sp.c.posting_date,
        sp.c.functional_amount, sp.c.old_reference, undo.c.posting_date.label("undone_on")).select_from(
        sp.outerjoin(original, and_(original.c.company_id == sp.c.company_id, sp.c.source_type != "opening",
                                    original.c.voucher_type == sp.c.source_type,
                                    original.c.voucher_id == sp.c.source_id))
        .outerjoin(undo, and_(undo.c.company_id == sp.c.company_id, undo.c.reverses_posting_id == original.c.id)))
        .where(sp.c.company_id == ctx.company_id, sp.c.posting_date <= last)).mappings()]
    if not items:
        return ZERO, ZERO, False
    paid_before, paid_by_end = _item_paid(ctx, before), _item_paid(ctx, end)
    credits = _supplier_credits(ctx, books, last)
    low = min(before, end)
    changed = {i["id"] for i in items if paid_before.get(i["id"], ZERO) != paid_by_end.get(i["id"], ZERO)
               or any(low < when <= last for when, _, _, _ in credits.get(i["id"], []))}
    wanted = [i for i in items if i["id"] in changed]
    lines: dict[tuple[str, str], list] = {}
    for source_type in sorted({i["source_type"] for i in wanted} - {"opening"}):
        for voucher_id, found in _lines_of(ctx, source_type, [i["source_id"] for i in wanted
                                                              if i["source_type"] == source_type]).items():
            lines[source_type, voucher_id] = found
    bills = []
    for i in wanted:
        old = i["source_type"] == "opening" or i["old_reference"] is not None
        own: dict[str, Decimal] = {}
        for account_id, debit in ([] if old else lines.get((i["source_type"], i["source_id"]), [])):
            if books.kind(account_id) != "payable":
                own[books.live(account_id)] = own.get(books.live(account_id), ZERO) + debit
        bills.append(_Bill(i["id"], i["source_number"], i["source_type"], _date(i["posting_date"]),
                           _date(i["undone_on"]), to_decimal(i["functional_amount"]), old, own,
                           credits.get(i["id"], []),
                           {"before": paid_before.get(i["id"], ZERO), "end": paid_by_end.get(i["id"], ZERO)},
                           books.old_item("bills", i["id"]) if old else None))
    was, now = _bills_on(bills, "before", before, ctx.currency), _bills_on(bills, "end", end, ctx.currency)
    for account in set(was.out) | set(now.out):
        v[account] += now.out[account] - was.out[account]
    books.old_counted["bills"] = now.counted - was.counted
    _landed(ctx, books, items, paid_before, paid_by_end, changed, landed_dated, before, end, v)
    opening = any(b.old for b in bills)
    return now.used - was.used, now.old - was.old, opening


def _landed(ctx: Ctx, books: _Books, items: list[dict], paid_before: dict, paid_by_end: dict, changed: set,
            landed_dated: bool, before: dt.date, end: dt.date, v: dict) -> None:
    """A landed cost follows the payment of the bill it names: each of its lines by the bill's paid share, from
    the day of the landed cost."""
    bills = {i["source_number"]: i for i in items if i["source_type"] == "supplier_bill"}
    if not landed_dated and not any(i["id"] in changed for i in bills.values()):
        return
    wanted = sorted(number for number, i in bills.items()
                    if (landed_dated and _date(i["posting_date"]) <= end) or i["id"] in changed)
    landed = _landed_costs(ctx, wanted) if wanted else {}
    if landed is None:
        if _any_posting(ctx, "stock_landed_cost"):
            raise _app_off("stock")
        return
    lines = _landed_lines(ctx, list(landed))
    for voucher_id, number in sorted(landed.items()):
        bill = bills[number]
        total = to_decimal(bill["functional_amount"])
        if total == 0:
            continue
        for day, done in ((before, paid_before.get(bill["id"], ZERO)), (end, paid_by_end.get(bill["id"], ZERO))):
            sign = 1 if day == end else -1
            for posted, account_id, net in lines.get(voucher_id, []):
                if posted <= day:
                    v[books.live(account_id)] -= sign * share_of(net, done, total, ZERO, ctx.currency)


def cash_view(ctx: Ctx, accounts: list[dict], start: dt.date, end: dt.date) -> CashView:
    """The cash view of the window: income and cost by account among `accounts`, the money paid ahead, every
    amount left out by name, the change of money and what of it is not explained."""
    books = _Books(ctx)
    sp, p = supplier_payable, m.posting
    shared_ids = set(ctx.conn.execute(select(p.c.id).select_from(sp.join(p, and_(
        p.c.company_id == sp.c.company_id, p.c.voucher_type == sp.c.source_type,
        p.c.voucher_id == sp.c.source_id))).where(
        sp.c.company_id == ctx.company_id, sp.c.source_type.not_in(["opening", "supplier_bill"]))).scalars())
    v: dict[str, Decimal] = defaultdict(Decimal)
    wages = cash_wages.wages(ctx, books, start, end)  # refuses a part of a wage payment with no answer
    money, pool, spool, landed_dated = _dated(ctx, books, start, end, shared_ids, v, wages)
    for key, amount in (wages.out.items() if wages is not None else ()):
        v[key] += amount
    used, kept, old, of_notes, opening = _customers(ctx, books, start, end, v)
    supplier_used, supplier_old, opening_bills = _suppliers(ctx, books, start, end, landed_dated, v)
    money_ahead = pool - used - kept - old
    v[NO_BILL] -= spool - supplier_used - supplier_old

    leaves = [a for a in accounts if not a["is_group"]]
    sums = {a["id"]: (-v.get(a["id"], ZERO), ZERO) for a in leaves}
    profit_accounts = {aid for aid, a in books.by_id.items() if a["root_type"] in ("income", "expense")}
    profit = money_ahead + sum((x for aid, x in v.items() if aid in profit_accounts), ZERO)
    left_out = []
    for key, amount in v.items():
        if not amount or key in profit_accounts:
            continue
        account = books.by_id.get(key)
        left_out.append(LeftOut(account["number"], account["name"], amount) if account
                        else LeftOut(None, key, amount))
    left_out.sort(key=lambda x: (-abs(x.amount), x.number or "", x.name))
    rest = sum((x.amount for x in left_out), ZERO)
    return CashView(sums, money_ahead, of_notes, left_out, money, money - profit - rest,
                    opening or opening_bills, is_enabled(ctx.conn, "tax"), old, supplier_old, books.old_counted["sales"],
                    books.old_counted["bills"], books.earlier)
