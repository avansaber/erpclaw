"""The owner's answer about the earlier books.

Books that start from earlier books hold old invoices and old bills: open at the start, posted against a temporary
account, so they have no income or cost line of their own. The cash report counts money on the day it comes in or
goes out, so it needs to know one thing that the books cannot know: did the earlier books count that money on its day
(the cash basis) or before (not the cash basis)? The owner says yes, no, or "I do not know". "I do not know" is no
answer: the report names the old money and leaves it out until an answer stands.

An answer (`earlier_books`) names, with yes, one income account and one cost account that the old invoices and old
bills count on, and may name the cost account of old wages. A second table (`earlier_books_item`) says, for an old
item, the sales tax inside it and, for an old bill, that it is for goods or machines (left out). An item with no row
counts whole. Answers are only added: the newest one counts and the older rows stay as the record. An answer posts
nothing. The only reader of it is the cash report.

`set_earlier_books` gives the answer at any time; the sign-off of a move asks once when old open items exist and no
answer stands, and gives it in the same card.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import Field
from sqlalchemy import func, select

from . import accounts as account_rows
from . import models as m
from .common import Ctx, Refusal, audit, new_id, now
from .dates import display_day
from .contracts import Input, Preview, Result, Service, ServiceModel, Shown, WriteContract, state_token
from .money import MINOR_UNITS, PLAIN, fmt, quantize, to_decimal
from .payable_tables import supplier_payable
from .plugins import call_service

SET = "set_earlier_books"
WRITE_SERVICE = "write_earlier_books"
QUESTION_CODE = "earlier_books_unknown"

INVOICE, CUSTOMER_BALANCE, BILL, SUPPLIER_BALANCE = "invoice", "customer_balance", "bill", "supplier_balance"
SALES_SIDE = (INVOICE, CUSTOMER_BALANCE)
BILL_SIDE = (BILL, SUPPLIER_BALANCE)
ZERO = Decimal("0")

ONE_ACCOUNT_WORDS = ("All old invoices count on this one account. If they were for more than one kind of income, the "
                     "total is right and the lines are not. The same holds for the old bills.")
LATE_WORDS = ("By your answer about the earlier books, an old invoice that you add now counts whole on {income} when "
              "it is paid, and an old bill whole on {cost}. To tell the sales tax inside one, or to leave out a bill "
              "for goods or machines, use set_earlier_books after you add it.")


@dataclass(frozen=True)
class OldItem:
    """An old invoice, an old balance of a customer, an old bill or an old balance of a supplier."""
    kind: str
    id: str
    number: str  # its number in these books; the lines of one opening card share the card's number
    party: str
    amount: Decimal  # in books money
    reference: str | None = None  # its number in the earlier books, when it has one
    name: str = ""  # how the card and the person name it: the number, or when lines share it, the old reference
    line: int | None = None  # an old balance typed by hand: the place of its line among the customer (or supplier)
    #                          lines of its opening card


def _line_name(x: OldItem) -> str:
    """An old balance typed by hand, by its line on the opening card: "OP-2025-00001 supplier line 1"."""
    side = "customer" if x.kind == CUSTOMER_BALANCE else "supplier"
    return f"{x.number} {side} line {x.line}"


def _named(items: list[OldItem]) -> list[OldItem]:
    """Give each item a name of its own: its number when no other item has it, else its old reference when no
    other item has that, else its number and its party when no other item has those, else its number and the
    place of its line on the opening card ("OP-2025-00001 customer line 2"). A name that another item still has
    (an old reference that is the number of another item) takes the place of the line too."""
    def count(values) -> dict[str, int]:
        seen: dict[str, int] = {}
        for value in values:
            if value:
                seen[value.casefold()] = seen.get(value.casefold(), 0) + 1
        return seen

    def by_line(x: OldItem) -> str:
        if x.line is None:  # an old invoice or bill whose number is the old reference of another item
            return f"{x.number} {x.party} {x.id}"
        return _line_name(x)

    numbers, references = count(x.number for x in items), count(x.reference for x in items)
    pairs = count(f"{x.number} {x.party}" for x in items)
    names = []
    for x in items:
        if numbers[x.number.casefold()] == 1:
            names.append(x.number)
        elif x.reference and references[x.reference.casefold()] == 1:
            names.append(x.reference)
        elif pairs[f"{x.number} {x.party}".casefold()] == 1:
            names.append(f"{x.number} {x.party}")
        else:
            names.append(by_line(x))
    taken = count(names)
    return [OldItem(x.kind, x.id, x.number, x.party, x.amount, x.reference,
                    name if taken[name.casefold()] == 1 else by_line(x), x.line)
            for x, name in zip(items, names)]


@dataclass(frozen=True)
class Answer:
    """The newest answer of the company.

    `cash` is True for yes (the earlier books were on the cash basis) and False for no; `basis` says the same as
    "cash" or "accrual". With yes, `income_account_id` and `cost_account_id` are the ids of the accounts that old
    invoices and old bills count on. **Old wages:** `wage_account_id` is the id of the cost account that old wages
    (the wages open in the opening balance) count on when they are paid; None when the answer is no, or when the
    owner named no account for them. All ids are as stored: a reader follows a merged account itself."""
    id: str
    seq: int
    cash: bool
    income_account_id: str | None
    cost_account_id: str | None
    wage_account_id: str | None
    answered_on: date
    taxes: dict[str, Decimal] = field(default_factory=dict)  # old item id -> the sales tax inside it
    left_out: frozenset = frozenset()  # old bill ids that are for goods or machines

    @property
    def basis(self) -> str:
        return "cash" if self.cash else "accrual"


@dataclass(frozen=True)
class OldWages:
    """The wages open at the start: what the opening balance credits on the accounts where a payroll map owes
    wages, and the cost accounts of the newest payroll maps, which the question offers ("6110 Wages")."""
    amount: Decimal = Decimal("0")
    offered: tuple[str, ...] = ()


def earlier_books(ctx: Ctx) -> Answer | None:
    """The newest answer of the company, or None when nobody has answered (or the answer was "I do not know")."""
    a, i = m.earlier_books, m.earlier_books_item
    row = ctx.conn.execute(select(a).where(a.c.company_id == ctx.company_id).order_by(a.c.seq.desc()).limit(1)
                           ).mappings().first()
    if row is None:
        return None
    taxes: dict[str, Decimal] = {}
    left: set[str] = set()
    for item in ctx.conn.execute(select(i).where(i.c.company_id == ctx.company_id, i.c.answer_id == row["id"])
                                 ).mappings():
        if to_decimal(item["tax"]) > 0:
            taxes[item["item_id"]] = to_decimal(item["tax"])
        if item["left_out"]:
            left.add(item["item_id"])
    return Answer(row["id"], row["seq"], row["basis"] == "cash", row["income_account_id"], row["cost_account_id"],
                  row["wage_account_id"], row["answered_on"], taxes, frozenset(left))


# ---------------------------------------------------------------- the old items

def old_items(ctx: Ctx, caller: str) -> list[OldItem]:
    """The old items of the books that stand: invoices from earlier books (the sales app), old balances of
    customers and of suppliers entered by hand, and bills from earlier books."""
    items: list[OldItem] = []
    try:
        found = call_service(ctx, caller, "sales.old_invoices", {})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        found = {"rows": []}
    items += [OldItem(INVOICE, r["invoice_id"], r["number"], r["customer"], to_decimal(r["amount"]),
                      r.get("old_number")) for r in found["rows"]]
    cor, party = m.customer_opening_receivable, m.party
    for r in ctx.conn.execute(select(cor.c.id, cor.c.source_number, cor.c.amount, cor.c.old_reference,
                                     cor.c.opening_sequence, party.c.name).join(
            party, (party.c.company_id == cor.c.company_id) & (party.c.id == cor.c.customer_id)).where(
            cor.c.company_id == ctx.company_id).order_by(cor.c.source_number, cor.c.id)).all():
        items.append(OldItem(CUSTOMER_BALANCE, r.id, r.source_number, r.name, to_decimal(r.amount),
                             r.old_reference, line=r.opening_sequence))
    sp = supplier_payable
    for r in ctx.conn.execute(select(sp.c.id, sp.c.source_type, sp.c.source_number, sp.c.functional_amount,
                                     sp.c.old_reference, sp.c.opening_sequence, party.c.name).join(
            party, (party.c.company_id == sp.c.company_id) & (party.c.id == sp.c.supplier_id)).where(
            sp.c.company_id == ctx.company_id,
            (sp.c.source_type == "opening") | (sp.c.old_reference.is_not(None))).order_by(
            sp.c.source_number, sp.c.id)).all():
        opening = r.source_type == "opening"
        items.append(OldItem(SUPPLIER_BALANCE if opening else BILL, r.id, r.source_number, r.name,
                             to_decimal(r.functional_amount), r.old_reference,
                             line=r.opening_sequence if opening else None))
    order = {kind: n for n, kind in enumerate((INVOICE, CUSTOMER_BALANCE, BILL, SUPPLIER_BALANCE))}
    return _named(sorted(items, key=lambda x: (order[x.kind], x.number, x.reference or "", x.line or 0, x.id)))


def totals(items: list[OldItem]) -> tuple[Decimal, Decimal]:
    """What the old invoices and the old bills came to: (invoices and customer balances, bills and supplier
    balances)."""
    return (sum((x.amount for x in items if x.kind in SALES_SIDE), ZERO),
            sum((x.amount for x in items if x.kind in BILL_SIDE), ZERO))


def _live_ids(ctx: Ctx) -> tuple[dict[str, dict], dict[str, str]]:
    """The accounts of the company by id, and for each the id of the live account that it ends on (a merged account
    ends on the account that it was merged into, through the chain)."""
    rows = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id)).mappings()}
    live: dict[str, str] = {}
    for aid in rows:
        end, seen = aid, {aid}
        while rows[end]["merged_into_id"] and rows[end]["merged_into_id"] in rows \
                and rows[end]["merged_into_id"] not in seen:
            end = rows[end]["merged_into_id"]
            seen.add(end)
        live[aid] = end
    return rows, live


def old_wages(ctx: Ctx, caller: str) -> OldWages:
    """The wages that were open at the start, read from the payroll maps (the payroll import app) and the opening
    balance. None when the app is off or its maps name no account that the opening balance credits."""
    try:
        found = call_service(ctx, caller, "payroll_import.map_accounts", {})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return OldWages()
    if not found["accounts"]:
        return OldWages()
    rows, live = _live_ids(ctx)
    owing: set[str] = set()
    offered: set[str] = set()
    for x in found["accounts"]:
        if x["account_id"] not in rows:
            continue
        target = rows[live[x["account_id"]]]
        if target["root_type"] == "liability":
            owing.add(target["id"])
        elif target["root_type"] == "expense" and x["newest"]:
            offered.add(target["id"])
    ids = [aid for aid, end in live.items() if end in owing]
    le, p = m.ledger_entry, m.posting
    amount = ZERO
    if ids:
        for r in ctx.conn.execute(select(le.c.functional_debit, le.c.functional_credit).join(
                p, p.c.id == le.c.posting_id).where(
                le.c.company_id == ctx.company_id, le.c.account_id.in_(ids),
                p.c.voucher_type.in_(["opening", "opening:reversal"]))).all():
            amount += to_decimal(r.functional_credit) - to_decimal(r.functional_debit)
    names = tuple(_name(rows[aid]) for aid in sorted(offered, key=lambda a: rows[a]["number"]))
    return OldWages(amount if amount > 0 else ZERO, names)


def wage_question(ctx: Ctx, wages: OldWages, too: bool = True) -> str:
    """The question about the cost account of old wages."""
    offered = f" The payroll map uses {' and '.join(wages.offered)}." if wages.offered else ""
    return (f"Wages of {fmt(wages.amount, ctx.currency)} were open {'too' if too else 'at the start'}. On which cost "
            f"account do they count when you pay them?{offered}")


def question(ctx: Ctx, items: list[OldItem], wages: OldWages | None = None) -> str:
    """The one question that the books ask when old open items or old wages exist and no answer stands."""
    sales, bills = totals(items)
    wages = wages or OldWages()
    parts = []
    if sales:
        parts.append(f"Old invoices of {fmt(sales, ctx.currency)}")
    if bills:
        parts.append(f"old bills of {fmt(bills, ctx.currency)}" if parts else f"Old bills of {fmt(bills, ctx.currency)}")
    if not parts:  # only wages were open
        return (f"{wage_question(ctx, wages, too=False)} Did your earlier books count money on the day it came in or "
                "went out (the cash basis)? Say yes, no, or I do not know. With yes, name one income account and one "
                "cost account for old invoices and old bills, and the cost account of the wages.")
    held = " and ".join(parts)
    asked = (f"{held} were open at the start. Did your earlier books count money on the day it came in or went out "
             "(the cash basis)? Say yes, no, or I do not know. With yes, name one income account and one cost "
             "account for them, and tell the sales tax inside each old invoice or bill that has any.")
    return f"{asked} {wage_question(ctx, wages)}" if wages.amount else asked


# ---------------------------------------------------------------- the answer as an input

class ItemTax(ServiceModel):
    """The sales tax inside one old invoice or bill."""
    item: str = Field(min_length=1, max_length=200,
                      description="The old invoice or old bill, by its number as the books show it. When the lines "
                                  "of one opening card share a number, by its old reference, or with none by its "
                                  "line, e.g. OP-2025-00001 customer line 2.")
    tax: str = Field(min_length=1, max_length=40,
                     description="The tax inside it, as exact decimal text, e.g. 20.00. It is less than its amount.")


class EarlierFields(Input):
    """The answer and what goes with it. The same fields stand on `set_earlier_books` and on the sign-off."""
    earlier_books: Literal["yes", "no", "unknown"] | None = Field(
        default=None,
        description="Did the earlier books count money on the day it came in or went out (the cash basis)? yes, "
                    "no, or unknown for 'I do not know'. Leave it out when the person has not said.")
    income_account: str | None = Field(
        default=None, max_length=200,
        description="With yes: the one income account (number or name) that old invoices count on when paid.")
    cost_account: str | None = Field(
        default=None, max_length=200,
        description="With yes: the one cost account (number or name) that old bills count on when paid.")
    wage_account: str | None = Field(
        default=None, max_length=200,
        description="With yes, when old wages were open too: the cost account that they count on when paid.")
    tax_inside: list[ItemTax] = Field(
        default_factory=list, max_length=500,
        description="With yes: the sales tax inside each old invoice or bill that has any.")
    left_out_bills: list[str] = Field(
        default_factory=list, max_length=500,
        description="With yes: the old bills that are for goods or machines, each by its number, or by its old "
                    "reference when the lines of one opening card share a number (with none, by its line, e.g. "
                    "OP-2025-00001 supplier line 2). They are left out.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


@dataclass
class Plan:
    """An answer, checked against the books: what it says, the old items, and the answer that stands."""
    answer: str  # "yes", "no" or "unknown"
    items: list[OldItem]
    standing: Answer | None
    wages: OldWages = field(default_factory=OldWages)
    income: dict | None = None
    cost: dict | None = None
    wage: dict | None = None
    taxes: list[tuple[OldItem, Decimal]] = field(default_factory=list)
    left_out: list[OldItem] = field(default_factory=list)


def _account(ctx: Ctx, said: str, root: str, what: str) -> dict:
    row = account_rows.find_account(ctx, said)
    name = f"{row['number']} {row['name']}"
    if row.get("merged_into_id"):
        raise Refusal(f"{name} was merged into another account. Name the account that it is now, for {what}.",
                      "earlier_books_accounts")
    if row["root_type"] != root or row["is_group"] or row["frozen"]:
        kind = "an income" if root == "income" else "a cost"
        raise Refusal(f"{name} is not {kind} account that can hold postings. Name {kind} account for {what}.",
                      "earlier_books_accounts")
    return row


def _tax(ctx: Ctx, number: str, said: str, amount: Decimal) -> Decimal:
    text = said.strip()
    try:
        tax = Decimal(text)
    except InvalidOperation:
        tax = None
    places = MINOR_UNITS.get(ctx.currency, 2)
    if tax is None or not PLAIN.fullmatch(text) or not tax.is_finite() or tax != tax.quantize(Decimal(1).scaleb(-places)):
        raise Refusal(f"The tax inside {number} must be an exact number with at most {places} decimal places.",
                      "earlier_books_tax")
    if tax < 0 or tax >= amount:
        raise Refusal(f"The tax inside {number} must be from 0.00 to less than its amount of "
                      f"{fmt(amount, ctx.currency)}; you said {fmt(tax, ctx.currency)}.", "earlier_books_tax")
    return tax


def _find(ctx: Ctx, items: list[OldItem], said: str, kinds: tuple[str, ...], what: str) -> OldItem:
    """The old item that the person named: by its name, else by its number, else by its old reference, else by
    its number and its party, else (an old balance typed by hand) by its line on the card, whatever its name."""
    key = said.strip().casefold()
    hits = ([x for x in items if x.name.casefold() == key] or [x for x in items if x.number.casefold() == key]
            or [x for x in items if (x.reference or "").casefold() == key]
            or [x for x in items if f"{x.number} {x.party}".casefold() == key]
            or [x for x in items if x.line is not None and _line_name(x).casefold() == key])
    if not hits:
        raise Refusal(f"{said.strip()} is no old {what} of these books. The old items are the invoices and bills "
                      "that came from earlier books, and the old balances of customers and suppliers.",
                      "earlier_books_item")
    hits = [x for x in hits if x.kind in kinds]
    if not hits:
        raise Refusal(f"{said.strip()} is not an old {what}.", "earlier_books_item")
    if len(hits) > 1:
        raise Refusal(f"More than one old item has the number {said.strip()}. Name one of them: "
                      + "; ".join(f"{x.name} ({x.party}, {fmt(x.amount, ctx.currency)})" for x in hits) + ".",
                      "earlier_books_item")
    return hits[0]


def plan_answer(ctx: Ctx, caller: str, inp: EarlierFields, *, items: list[OldItem] | None = None,
                wages: OldWages | None = None) -> Plan:
    """Check an answer against the books. Refuses a field that does not fit the answer, an account that cannot
    hold the old money, an item that is no old item or whose tax is not less than its amount, and a yes with no
    cost account for old wages when wages were open at the start."""
    items = old_items(ctx, caller) if items is None else items
    wages = old_wages(ctx, caller) if wages is None else wages
    plan = Plan(inp.earlier_books or "unknown", items, earlier_books(ctx), wages)
    said_more = bool(inp.income_account or inp.cost_account or inp.wage_account or inp.tax_inside
                     or inp.left_out_bills)
    if plan.answer != "yes":
        if said_more:
            raise Refusal("The accounts, the tax inside an item and the bills left out go with the answer yes. "
                          "Leave them out, or say yes.", "earlier_books_answer")
        return plan
    if not inp.income_account or not inp.cost_account:
        raise Refusal("With yes, name one income account and one cost account for the old invoices and old bills.",
                      "earlier_books_accounts")
    plan.income = _account(ctx, inp.income_account, "income", "the old invoices")
    plan.cost = _account(ctx, inp.cost_account, "expense", "the old bills")
    if inp.wage_account:
        plan.wage = _account(ctx, inp.wage_account, "expense", "the old wages")
    elif wages.amount:
        raise Refusal(wage_question(ctx, wages, too=bool(items)), "earlier_books_wages")
    seen: set[str] = set()
    for entry in inp.tax_inside:
        item = _find(ctx, items, entry.item, (*SALES_SIDE, *BILL_SIDE), "invoice or bill")
        if item.id in seen:
            raise Refusal(f"The tax inside {item.name} is said twice.", "earlier_books_item")
        seen.add(item.id)
        tax = _tax(ctx, item.name, entry.tax, item.amount)
        if tax > 0:
            plan.taxes.append((item, tax))
    left: set[str] = set()
    for said in inp.left_out_bills:
        item = _find(ctx, items, said, BILL_SIDE, "bill")
        if item.id in left:
            raise Refusal(f"{item.name} is named twice as left out.", "earlier_books_item")
        left.add(item.id)
        plan.left_out.append(item)
    for item, _ in plan.taxes:
        if item.id in left:
            raise Refusal(f"{item.name} is left out, so it has no tax to tell.", "earlier_books_item")
    return plan


def token_parts(plan: Plan) -> list:
    """What the card's state token holds: the newest answer, each field, and the old money it was asked about."""
    sales, bills = totals(plan.items)
    return [plan.standing.id if plan.standing else "none", plan.answer,
            plan.income["id"] if plan.income else "", plan.cost["id"] if plan.cost else "",
            plan.wage["id"] if plan.wage else "",
            json.dumps(sorted((x.id, format(t, "f")) for x, t in plan.taxes)),
            json.dumps(sorted(x.id for x in plan.left_out)), format(sales, "f"), format(bills, "f"),
            format(plan.wages.amount, "f")]


def start_of_books(ctx: Ctx) -> date:
    from .setup import books_start

    return books_start(ctx)


def stock_at_start(ctx: Ctx) -> Decimal:
    """What the stock accounts held on the books' start, in books money."""
    le, p, a = m.ledger_entry, m.posting, m.account
    rows = ctx.conn.execute(select(le.c.functional_debit, le.c.functional_credit).join(
        p, p.c.id == le.c.posting_id).join(a, a.c.id == le.c.account_id).where(
        le.c.company_id == ctx.company_id, a.c.account_type == "stock",
        p.c.posting_date <= start_of_books(ctx))).all()
    return sum((to_decimal(r.functional_debit) - to_decimal(r.functional_credit) for r in rows), ZERO)


def _name(account: dict) -> str:
    return f"{account['number']} {account['name']}"


def card_rows(ctx: Ctx, sh: Shown, plan: Plan) -> None:
    """The lines and warnings of an answer on a card: the same words on `set_earlier_books` and on the sign-off."""
    sales, bills = totals(plan.items)
    if plan.answer == "yes":
        sh.line("Earlier books", "on the cash basis")
        if sales:
            sh.line("Old invoices", f"{sh.amount(sales)}, count on {_name(plan.income)} when they are paid")
        if bills:
            sh.line("Old bills", f"{sh.amount(bills)}, count on {_name(plan.cost)} when they are paid")
        if plan.wage:
            held = f"{sh.amount(plan.wages.amount)}, " if plan.wages.amount else ""
            sh.line("Old wages", f"{held}count on {_name(plan.wage)} when they are paid")
        if plan.taxes:
            for item, tax in plan.taxes:
                sh.line(f"Sales tax inside {item.name}", sh.amount(tax))
        else:
            sh.line("Sales tax inside the old invoices and bills", "none")
        sh.line("Left out, goods or machines", sh.listed(plan.left_out, lambda x: x.name) or "none")
        sh.warning(ONE_ACCOUNT_WORDS)
        stock = stock_at_start(ctx)
        if stock > 0 and bills and not plan.left_out:
            sh.warning(f"The books started with stock of {sh.amount(stock)}. An old bill for these goods would count "
                       "twice. Name it to leave it out.")
    elif plan.answer == "no":
        sh.line("Earlier books", "not on the cash basis")
        if sales:
            sh.line("Old invoices", f"{sh.amount(sales)}, do not count: your earlier books counted them before")
        if bills:
            sh.line("Old bills", f"{sh.amount(bills)}, do not count: your earlier books counted them before")
        if plan.wages.amount:
            sh.line("Old wages", f"{sh.amount(plan.wages.amount)}, do not count: your earlier books counted them "
                                 "before")
    else:
        sh.line("Earlier books", "not answered")
        sh.warning("The cash report names the money on old invoices and old bills and leaves it out until you "
                   "answer. Say it once with set_earlier_books and the report is right.")
        return
    if plan.answer == "no" and plan.standing is None:
        return  # no answer stood before, and "no" is what the reports already do: no figure changes
    sh.warning(f"Cash reports of all days since {display_day(start_of_books(ctx))} change.")


def standing_line(ctx: Ctx, sh: Shown, plan: Plan) -> None:
    """One line that says what the books hold now."""
    a = plan.standing
    if a is None:
        sh.line("Answer now", "none")
        return
    sh.line("Answer now", f"{'yes, on the cash basis' if a.cash else 'no, not on the cash basis'}, "
                          f"given on {display_day(a.answered_on)}")


def late_warning(ctx: Ctx) -> str | None:
    """The sentence for a card that adds an old invoice or bill after a yes, or None. It names the accounts that the
    money counts on now: a merged account by the account that it was merged into."""
    a = earlier_books(ctx)
    if a is None or not a.cash:
        return None
    rows, live = _live_ids(ctx)
    return LATE_WORDS.format(income=_name(rows[live[a.income_account_id]]),
                             cost=_name(rows[live[a.cost_account_id]]))


# ---------------------------------------------------------------- writing

def write_answer(ctx: Ctx, plan: Plan, key: str) -> str | None:
    """Insert the answer and what it says of each item; return its id. "I do not know" writes nothing."""
    if plan.answer == "unknown":
        return None
    a, i = m.earlier_books, m.earlier_books_item
    last = ctx.conn.execute(select(func.max(a.c.seq)).where(a.c.company_id == ctx.company_id)).scalar()
    answer_id = new_id()
    cash = plan.answer == "yes"
    ctx.conn.execute(a.insert().values(
        id=answer_id, company_id=ctx.company_id, seq=(last or 0) + 1, basis="cash" if cash else "accrual",
        income_account_id=plan.income["id"] if cash else None, cost_account_id=plan.cost["id"] if cash else None,
        wage_account_id=plan.wage["id"] if plan.wage else None, answered_by=ctx.actor, answered_on=ctx.today,
        created_at=now(), card_key=key))
    left = {x.id for x in plan.left_out}
    rows = {item.id: (item, tax) for item, tax in plan.taxes}
    for item in plan.left_out:
        rows.setdefault(item.id, (item, ZERO))
    for item, tax in rows.values():
        ctx.conn.execute(i.insert().values(
            id=new_id(), company_id=ctx.company_id, answer_id=answer_id, kind=item.kind, item_id=item.id,
            currency=ctx.currency, tax=quantize(tax, ctx.currency), left_out=item.id in left))
    audit(ctx, SET, "earlier_books", answer_id, detail={"answer": plan.answer})
    return answer_id


def _result_text(plan: Plan) -> str:
    if plan.answer == "yes":
        return ("The books know that your earlier books counted money on the day it came in or went out. Old "
                "invoices and old bills count on the day they are paid. Nothing was posted.")
    if plan.answer == "no":
        return ("The books know that your earlier books did not count money on the day it came in or went out. "
                "Old invoices and old bills do not count in the cash report. Nothing was posted.")
    return "Nothing was changed: the books do not know if your earlier books counted money on its day."


# ---------------------------------------------------------------- the card

class SetEarlierBooks(EarlierFields):
    pass


def _require_answer(inp: EarlierFields) -> None:
    if inp.earlier_books not in ("yes", "no"):
        raise Refusal("Say yes or no: did your earlier books count money on the day it came in or went out (the "
                      "cash basis)? To leave it unanswered, change nothing.", "earlier_books_answer")


def preview_set(ctx: Ctx, inp: SetEarlierBooks) -> Preview:
    _require_answer(inp)
    plan = plan_answer(ctx, "core", inp)
    sh = Shown(ctx.currency)
    sh.title("Earlier books: on the cash basis" if plan.answer == "yes" else "Earlier books: not on the cash basis")
    standing_line(ctx, sh, plan)
    card_rows(ctx, sh, plan)
    sh.book("Nothing is posted to your books.")
    return Preview(sh.card(), state_token(*token_parts(plan)))


def read_set_set(ctx: Ctx, inp: SetEarlierBooks) -> list[tuple[str, str]]:
    standing = earlier_books(ctx)
    return [("earlier_books", standing.id)] if standing else []


def commit_set(ctx: Ctx, inp: SetEarlierBooks, key: str) -> Result:
    _require_answer(inp)
    plan = plan_answer(ctx, "core", inp)
    write_answer(ctx, plan, key)
    return Result(_result_text(plan), {"answer": plan.answer})


def find_set(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(m.earlier_books.c.basis).where(
        m.earlier_books.c.company_id == ctx.company_id, m.earlier_books.c.card_key == key)).first()
    if row is None:
        return None
    plan = Plan("yes" if row.basis == "cash" else "no", [], None)
    return Result(_result_text(plan), {"answer": plan.answer})


SET_EARLIER_BOOKS = WriteContract(
    SET, "core", "write",
    "Say whether the earlier books counted money on the day it came in or went out (the cash basis), and with yes "
    "name the income and cost accounts that old invoices and old bills count on. It posts nothing; it changes the "
    "cash report of all days since the start.",
    SetEarlierBooks, preview=preview_set, commit=commit_set, find_by_operation_key=find_set, read_set=read_set_set,
    plain="say how the earlier books counted money", planned_name="answering about the earlier books",
    moves_money=False, no_date_reason={"en": "The answer posts nothing."}, policy_class="ask")


# ---------------------------------------------------------------- the service for the sign-off of a move

class WriteAnswerIn(ServiceModel):
    earlier_books: Literal["yes", "no", "unknown"]
    income_account: str | None = None
    cost_account: str | None = None
    wage_account: str | None = None
    tax_inside: list[ItemTax] = Field(default_factory=list)
    left_out_bills: list[str] = Field(default_factory=list)
    card_key: str = Field(min_length=1, max_length=36)


class WriteAnswerOut(ServiceModel):
    id: str | None


def write_answer_service(ctx: Ctx, inp: WriteAnswerIn) -> dict:
    fields = EarlierFields(earlier_books=inp.earlier_books, income_account=inp.income_account,
                           cost_account=inp.cost_account, wage_account=inp.wage_account,
                           tax_inside=list(inp.tax_inside), left_out_bills=list(inp.left_out_bills))
    plan = plan_answer(ctx, "core", fields)
    return {"id": write_answer(ctx, plan, inp.card_key)}


SERVICES = [Service(WRITE_SERVICE, "write", WriteAnswerIn, WriteAnswerOut, write_answer_service)]
