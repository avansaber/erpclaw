"""Ask a deposit on an open quote, and the deposits a quote's conversion takes off.

A deposit is a submitted invoice of one line with no item, posted to a liability account the owner names, with
the taxes the owner names: the receivable (the customer) against the deposit account and each tax. It moves no
stock. The quote stays open: nothing here flips it. A row in `sales_invoice_deposit` ties the invoice to the
quote. The conversion of the quote (`quote_convert`) takes each deposit that stands (its invoice not cancelled)
off the final invoice, one deduction line each, mirroring the deposit's stored line and tax rows exactly.

A deposit is not discounted or written off (it would leave the netting with its money still held), and a
deposit a standing final invoice takes off is not cancelled before that final is. A deposit goes back as a whole by
a credit note, while no final invoice takes it off: then no conversion takes it off any more. A credit of the whole
final invoice puts its deposit lines back, so the deposit stands on its account again.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field, field_validator
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.plugins import call_service
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.masters import customer_label
from erpclaw_core.money import MoneyError, fmt, fmt_qty, quantize, to_amount, to_decimal

from . import quote_convert as qc
from . import service as s
from . import stock_sales as ss
from . import tables as t
from .discounts import DiscountText, Percent

STAYS_OPEN = "{estimate} stays open; converting it takes this deposit off."
NO_TAX_ON_DEPOSIT = "No tax on this deposit. If tax is due now, name it."


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


# ---------------------------------------------------------------- the deposits of a quote

def _standing(ctx: Ctx, *where) -> list[dict]:
    """The deposit invoices that stand (not cancelled, and not given back by a credit note that stands) under the
    conditions given, in the order they were asked: each its invoice row with the deposit row's `percent`."""
    given_back = select(t.credit_note.c.id).where(
        t.credit_note.c.company_id == ctx.company_id, t.credit_note.c.invoice_id == t.invoice.c.id,
        s.note_standing(ctx, t.credit_note.c.id)).exists()
    rows = ctx.conn.execute(select(t.invoice, t.invoice_deposit.c.percent,
                                   t.invoice_deposit.c.created_at.label("asked_at")).select_from(
        t.invoice_deposit.join(t.invoice, (t.invoice.c.company_id == t.invoice_deposit.c.company_id)
                               & (t.invoice.c.id == t.invoice_deposit.c.invoice_id))).where(
        t.invoice_deposit.c.company_id == ctx.company_id, *where,
        t.invoice.c.status != "cancelled", ~given_back)).mappings()
    return sorted((dict(r) for r in rows), key=lambda r: (r["asked_at"], r["number"]))


def standing_deposits(ctx: Ctx, estimate_id: str) -> list[dict]:
    """The deposit invoices of a quote that stand, in the order they were asked."""
    return _standing(ctx, t.invoice_deposit.c.estimate_id == estimate_id)


def deposit_row(ctx: Ctx, invoice_id: str) -> dict | None:
    """The deposit row of an invoice, else None (the invoice is no deposit)."""
    row = ctx.conn.execute(select(t.invoice_deposit).where(
        t.invoice_deposit.c.company_id == ctx.company_id,
        t.invoice_deposit.c.invoice_id == invoice_id)).mappings().first()
    return dict(row) if row is not None else None


def estimate_number(ctx: Ctx, estimate_id: str) -> str:
    """A quote's number by its id, through the quotes plugin's declared read; the id itself when the quote
    cannot be read there."""
    try:
        found = call_service(ctx, "sales", "sales_quotes.get_estimate",
                             {"estimate_id": estimate_id, "by_row_id": True})
    except Refusal as exc:
        if exc.code not in ("estimate_unknown", "plugin_not_enabled"):
            raise
        return estimate_id
    return found.get("number") or estimate_id


def refuse_deposit(ctx: Ctx, inv: dict) -> None:
    """A deposit invoice takes no discount and no write-off: refused with the way to drop it."""
    row = deposit_row(ctx, inv["id"])
    if row is not None:
        raise Refusal(f"{inv['number']} is a deposit on {estimate_number(ctx, row['estimate_id'])}. "
                      "Credit it to give it back.", "deposit_invoice")


def given_back_words(ctx: Ctx, sh: Shown, inv: dict, rows: list[tuple[str | None, Decimal, dict]],
                     figures: list[str] | None = None) -> list[str]:
    """What a credit note does to deposits, one sentence each: a deposit that goes back, or the deposits that a
    whole credit of a final invoice puts back on their account. `rows` are the note's lines without an item: the
    deposit invoice a line puts back (or None), its amount, its account. For an answer (`figures`) each figure is
    a figure of its text, and is added to the list."""
    def money(v: Decimal, of: str) -> str:
        if figures is None:
            return sh.amount(v)
        figures.append(sh.amount(v, "deposit", of))
        return figures[-1]

    out = []
    row = deposit_row(ctx, inv["id"])
    if row is not None and rows:
        account = rows[0][2]
        out.append(f"Deposit {inv['number']}, {money(sum((a for _, a, _ in rows), Decimal(0)), inv['number'])}, "
                   f"back from {_label(account)}. {estimate_number(ctx, row['estimate_id'])} will not take it off "
                   "any more.")
    for deposit_id, amount, account in rows:
        if deposit_id is None:
            continue
        number = ctx.conn.execute(select(t.invoice.c.number).where(
            t.invoice.c.company_id == ctx.company_id, t.invoice.c.id == deposit_id)).scalar_one()
        out.append(f"Deposit {number} stands again: {money(-amount, number)} on {_label(account)}. "
                   f"Credit {number} to give it back.")
    return out


@dataclass
class Netted:
    """A standing deposit as a final invoice takes it off: the deposit invoice, its one line, its stored tax
    rows' ids, and the deduction that mirrors it."""
    invoice: dict
    line: dict
    tax_ids: list
    deduction: s.Deduction


def deductions_for(ctx: Ctx, estimate_id: str) -> list[Netted]:
    """One deduction for each deposit of the quote that stands, in the order they were asked: the deposit's
    line amount negated, its account, the note "Less deposit INV-...", and its stored tax rows negated with
    the same tax version ids. Nothing is computed again."""
    out = []
    for inv in standing_deposits(ctx, estimate_id):
        lines = s.invoice_lines(ctx, inv["id"])
        assert len(lines) == 1 and lines[0]["item_id"] is None, "a deposit is one account line"
        line = lines[0]
        account = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.id == line["account_id"])).mappings().one()
        stored = s.read_stored_tax(ctx, "sales_invoice", inv["id"], inv["total"])
        slot = stored.by_no.get(1) if stored is not None else None
        amount = -to_decimal(line["amount"])
        if slot is None or not slot.taxes:
            taxed = s.TaxedLine(amount, [])
        else:
            taxed = s.TaxedLine(-slot.base, [{**item, "base": -item["base"], "amount": -item["amount"]}
                                             for item in slot.taxes])
        out.append(Netted(inv, line, list(stored.stored_ids) if stored is not None else [],
                          s.Deduction(dict(account), f"Less deposit {inv['number']}", amount, inv["id"], taxed)))
    return out


def posting_books(sh: Shown, ctx: Ctx, posting: list, customer: dict) -> None:
    """A posting's lines as the card's books rows, each signed by its account's normal side: the receivable
    names the customer, the sales account reads "Sales", any other account its name and number."""
    ar = ledger.account_by_number(ctx, s.AR)["id"]
    sales = ledger.account_by_number(ctx, s.SALES)["id"]
    for ln in posting:
        acc = ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id, m.account.c.id == ln.account_id)).mappings().one()
        debit = ln.debit > 0
        sign = "+" if debit == (acc["normal_side"] == "debit") else "-"
        figure = sh.amount(ln.debit if debit else ln.credit)
        if ln.account_id == ar:
            sh.book(f"Accounts Receivable ({customer['name']}) {sign}{figure}")
        elif ln.account_id == sales:
            sh.book(f"Sales {sign}{figure}")
        else:
            sh.book(f"{acc['name']} ({acc['number']}) {sign}{figure}")


# ---------------------------------------------------------------- the deposit account

def _label(a: dict) -> str:
    return f"{a['number']} {a['name']}"


#: The name this engine proposes for the account that holds deposits (also in the words of a refusal below).
DEPOSITS_NAME = "Customer Deposits"
#: The name of the account for money that came in before the work, in the chart of the US app.
BEFORE_WORK_NAME = "Unearned Revenue"


DEFAULT_WORDS = {
    "default_account": "the account of customer deposits.",
    "last_deposit_account": "the same account as the last one, {last}.",
    "money_before_work": "the account for money that came in before the work.",
}


def _last_deposit_account(ctx: Ctx, eligible: list[dict]) -> tuple[dict, str] | None:
    """The account of the last deposit invoice of these books that stands, when that account can still hold a
    deposit, with the number of that invoice. A deposit that was given back or cancelled stands no more, and
    a frozen account is no longer one to use."""
    standing = _standing(ctx)
    if not standing:
        return None
    last = standing[-1]
    lines = s.invoice_lines(ctx, last["id"])
    if len(lines) != 1 or lines[0]["account_id"] is None:
        return None
    found = [a for a in eligible if a["id"] == lines[0]["account_id"]]
    return (found[0], last["number"]) if found else None


def deposit_account(ctx: Ctx, said: str | None) -> dict:
    """The liability account the deposit is held in: a live leaf (not a group, not frozen) of root liability with
    no role, found by number or name. Left out, it is the first that fits: the account named for customer
    deposits; the account of the last deposit of these books that stands; the account for money that came in
    before the work. Else it is asked for, with those accounts as choices."""
    from erpclaw_core.masters import normalise_name

    rows = [dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id)).mappings()]
    eligible = sorted((a for a in rows if a["root_type"] == "liability" and not a["is_group"]
                       and not a["frozen"] and not a["account_type"]), key=lambda a: a["number"])
    labels = [_label(a) for a in eligible]
    choices = [{"label": lb, "ref": {"account": a["number"]}} for lb, a in zip(labels, eligible)]
    if not said or not said.strip():
        # No account was named: an account that the books themselves point to is a default that the card shows.
        # Any other single liability account is not taken for money: it is asked.
        named = [a for a in eligible if normalise_name(a["name"]) == normalise_name(DEPOSITS_NAME)]
        if len(named) == 1:
            return {**named[0], "default_why": "default_account"}
        last = _last_deposit_account(ctx, eligible)
        if last is not None:
            return {**last[0], "default_why": "last_deposit_account", "default_from": last[1]}
        before = [a for a in eligible if normalise_name(a["name"]) == normalise_name(BEFORE_WORK_NAME)]
        if len(before) == 1:
            return {**before[0], "default_why": "money_before_work"}
        listed = f" The liability accounts are: {', '.join(labels)}." if labels else (
            " There is none yet: add one under liabilities first, e.g. " + DEPOSITS_NAME + ".")
        raise Refusal("Which liability account holds the deposit?" + listed, "deposit_account_needed",
                      options=labels, field="account", choices=choices)
    hit = [a for a in rows if a["number"] == said.strip() or normalise_name(a["name"]) == normalise_name(said)
           or normalise_name(_label(a)) == normalise_name(said)]
    if len(hit) == 1:
        a = hit[0]
        if a not in eligible:
            raise Refusal(f"{a['number']} {a['name']} is not a usable liability account.", "account_not_liability",
                          options=labels, field="account", choices=choices)
        return a
    raise Refusal(f"I can't find a liability account called '{said}'. "
                  + (f"The liability accounts are: {', '.join(labels)}." if labels else ""),
                  "account_unknown", options=labels, field="account", choices=choices)


# ---------------------------------------------------------------- request_deposit

class RequestDeposit(Input):
    estimate: str = Field(description="The quote number, e.g. EST-2026-00001.", max_length=30)
    percent: Percent | None = Field(default=None, description="The deposit as a percent of the quote total, e.g. 20.")
    amount: DiscountText | None = Field(default=None, description="The deposit as an amount, e.g. 300.00.")
    account: str | None = Field(default=None, max_length=200, description=(
        "The liability account that holds the deposit, by number or name, e.g. 2160. "
        "Leave out when the owner named none."))
    taxes: list[str] | None = Field(
        default=None, max_length=5,
        description=("The taxes on the deposit, each exactly as the owner said it, e.g. VAT. "
                     "Leave out when the owner named no tax."))

    @field_validator("taxes", mode="before")
    @classmethod
    def _clean_taxes(cls, value):
        return s.named_taxes(value)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """A deposit is dated today, so the card carries no books date."""
        return True


@dataclass
class DepositPlan:
    quote: dict
    customer: dict
    percent: Decimal | None
    amount: Decimal
    account: dict
    taxes: list[str]
    priced: list
    tax: s.InvoiceTax
    total: Decimal
    standing: list[dict]

    @property
    def note(self) -> str:
        text = f"Deposit on {self.quote['number']}"
        return f"{text} ({fmt_qty(self.percent)}%)" if self.percent is not None else text


def _deposit_money(ctx: Ctx, inp: RequestDeposit, quote_total: Decimal) -> tuple[Decimal | None, Decimal]:
    if inp.percent is not None and inp.amount is not None:
        raise Refusal("Give either percent or amount, not both.", "deposit_both")
    if inp.percent is None and inp.amount is None:
        raise Refusal("Give a percent or an amount for the deposit.", "deposit_missing")
    if inp.percent is not None:
        p = to_decimal(inp.percent)
        if p <= 0 or p >= 100:
            raise Refusal("The deposit percent must be more than 0 and less than 100.", "deposit_bad_percent",
                          field="percent")
        money = quantize(quote_total * p / 100, ctx.currency)
        if money <= 0:
            raise Refusal(f"A deposit of {fmt_qty(p)}% on {fmt(quote_total, ctx.currency)} {ctx.currency} comes "
                          "to nothing at the currency's smallest unit.", "deposit_bad_percent", field="percent")
        return p, money
    try:
        money = to_amount(inp.amount, ctx.currency)
    except MoneyError as e:
        raise Refusal(f"The deposit must be a plain amount in {ctx.currency}: {e}.", "bad_amount",
                      field="amount") from None
    if money <= 0:
        raise Refusal("The deposit must be more than zero.", "bad_amount", field="amount")
    return None, money


def _plan(ctx: Ctx, inp: RequestDeposit) -> DepositPlan:
    """The deposit as the card shows it and the commit writes it: the quote open and still valid, a percent or
    an amount, the account, the taxes at today's version, and every standing deposit with this one below the
    quote total."""
    quote = qc._get_quote(ctx, inp.estimate)
    qc.refuse_closed(ctx, quote)
    customer = qc._customer(ctx, quote)
    quote_total = to_decimal(quote["total"])
    percent, amount = _deposit_money(ctx, inp, quote_total)
    account = deposit_account(ctx, inp.account)
    names = list(inp.taxes or [])
    priced, _ = s.price_lines(ctx, [(None, amount)], line_accounts=[{"account": account, "note": None}])
    tax = s.plan_invoice_tax(ctx, customer["id"], priced, ctx.today, [amount], [names])
    total = tax.total if tax.by_tax else amount
    standing = standing_deposits(ctx, quote["id"])
    held = sum((to_decimal(d["total"]) for d in standing), Decimal(0)) + total
    if held >= quote_total:
        raise Refusal(f"The deposits on {quote['number']} would come to {fmt(held, ctx.currency)} {ctx.currency} "
                      f"with this one; they must stay below the quote total of {fmt(quote_total, ctx.currency)} "
                      f"{ctx.currency}.", "deposit_too_large")
    return DepositPlan(quote, customer, percent, amount, account, names, priced, tax, total, standing)


def preview_deposit(ctx: Ctx, inp: RequestDeposit) -> Preview:
    plan = _plan(ctx, inp)
    quote, cust = plan.quote, plan.customer
    sh = Shown(ctx.currency)
    sh.line("Quote", quote["number"])
    sh.line("Customer", customer_label(ctx, cust))
    deposit = _money(sh, plan.amount)
    if plan.percent is not None:
        deposit += f" ({fmt_qty(plan.percent)}% of {sh.amount(to_decimal(quote['total']))})"
    sh.line("Deposit", deposit)
    for item in plan.tax.by_tax:
        sh.line("Tax", f"{item['name']} on {sh.amount(item['base'])} = {sh.amount(item['amount'])}")
    if not s.has_tax_rows(plan.tax) and ss.sales_tax_left_out(ctx, cust["id"]):
        sh.warning(NO_TAX_ON_DEPOSIT)  # the books charge a tax and this deposit names none
    sh.line("Total", _money(sh, plan.total))
    sh.line("Account", _label(plan.account))
    if plan.account.get("default_why"):
        sh.filled("account", plan.account["number"], plan.account["default_why"],
                  f"{_label(plan.account)}: you did not send account, so the deposit goes to "
                  + DEFAULT_WORDS[plan.account["default_why"]].format(last=plan.account.get("default_from")))
    due = s.invoice_due_date(cust, ctx.today)
    sh.line("Due", f"{due:%d %b %Y}")
    sh.line("Quote stays open", STAYS_OPEN.format(estimate=quote["number"]))
    bases = s.sale_leg_bases([plan.amount], plan.tax.by_no if plan.tax.by_tax else None, [1]) or [plan.amount]
    posting = s.invoice_posting_lines(ctx, cust["id"], plan.total, plan.tax.untaxed if plan.tax.by_tax else None,
                                      plan.tax.by_tax, line_bases=bases, line_tags=[None],
                                      line_accounts=[plan.account["id"]])
    ledger.check_post(ctx, ctx.today, "sales_invoice", None, posting)
    posting_books(sh, ctx, posting, cust)
    sh.title("Request a deposit on a quote")
    token = state_token(quote["id"], quote["status"], quote["total"], quote["valid_till"], quote["converted_invoice_id"],
                   cust["id"], ctx.today, plan.percent, plan.amount, plan.total, plan.account["id"],
                   plan.account["frozen"], *plan.tax.rate_ids,
                   *[(item["tax_id"], item["base"], item["amount"]) for item in plan.tax.by_tax],
                   *[(d["id"], d["status"], d["total"]) for d in plan.standing])
    # the approval amount: the deposit invoice's total, in the books currency (a deposit is always in it)
    return Preview(sh.card(), token, needs=ApprovalNeeds(amount=plan.total))


def read_set_deposit(ctx: Ctx, inp: RequestDeposit) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    return [("company", ctx.company_id), ("party", plan.customer["id"]),
            ("fiscal_period", ledger.find_period(ctx, ctx.today)["id"]),
            ("sales_estimate", plan.quote["id"]),
            *[("sales_invoice", d["id"]) for d in plan.standing],
            ("account", plan.account["id"]),
            *[("tax_rate", tid) for tid in plan.tax.rate_ids]]


def _deposit_result(ctx: Ctx, estimate: str, customer: str, number: str, total: Decimal, due) -> Result:
    sh = Shown(ctx.currency)
    shown = _money(sh, total, "total", number)
    text = (f"Requested a deposit on quote {estimate} for {customer}: invoice {number}, {shown}, "
            f"due {due:%d %b %Y}.")
    return Result(text, {"number": number, "estimate": estimate, "total": str(total)}, [shown], sh.amounts)


def commit_deposit(ctx: Ctx, inp: RequestDeposit, key: str) -> Result:
    plan = _plan(ctx, inp)
    r = s.create_invoice(ctx, plan.customer, [(None, plan.amount)], ctx.today, submit=True, operation_key=key,
                         line_taxes=[plan.taxes], line_accounts=[{"account": plan.account, "note": plan.note}])
    ctx.conn.execute(t.invoice_deposit.insert().values(
        id=new_id(), company_id=ctx.company_id, invoice_id=r["id"], estimate_id=plan.quote["id"],
        percent=plan.percent, created_at=now()))
    return _deposit_result(ctx, plan.quote["number"], plan.customer["name"], r["number"], r["total"], r["due"])


def deposit_by_key(ctx: Ctx, key: str) -> Result | None:
    inv = ctx.conn.execute(select(t.invoice).where(t.invoice.c.operation_key == key)).mappings().first()
    if inv is None:
        return None
    row = deposit_row(ctx, inv["id"])
    if row is None:
        return None
    return _deposit_result(ctx, estimate_number(ctx, row["estimate_id"]), s.customer_name(ctx, inv["customer_id"]),
                           inv["number"], inv["total"], inv["due_date"])


REQUEST_DEPOSIT = WriteContract(
    "request_deposit", "sales", "write",
    "Ask a deposit on an open quote: an invoice of its own, held in a liability account; converting the quote "
    "takes it off the final invoice.",
    RequestDeposit, preview=preview_deposit, commit=commit_deposit,
    find_by_operation_key=deposit_by_key, read_set=read_set_deposit,
    amounts=("total",), moves_money=True, policy_class="ask",
    no_date_reason={"en": "A deposit is dated today."})

CONTRACTS = [REQUEST_DEPOSIT]

DECLARES = {"tool_areas": {"request_deposit": ToolPlace(area="quotes_orders", place=65)}}


# ---------------------------------------------------------------- the sales figures' reads

def deposit_invoice_ids(ctx: Ctx, ids: list[str]) -> set[str]:
    """Which of these invoices are deposits: no sale, so the sales figures leave them out.

    The company's deposits are read and matched here: the invoices asked about are every one of a period, more
    than one statement can carry as parameters."""
    if not ids:
        return set()
    return set(ids) & set(ctx.conn.execute(select(t.invoice_deposit.c.invoice_id).where(
        t.invoice_deposit.c.company_id == ctx.company_id)).scalars())


def netted_deposits(ctx: Ctx, ids: list[str]) -> dict[str, list[dict]]:
    """For each of these invoices that takes deposits off, the deposit invoices it takes off (their rows), in its
    line order."""
    if not ids:
        return {}
    wanted = set(ids)
    dep = t.invoice.alias("deposit")
    rows = ctx.conn.execute(select(t.invoice_line.c.invoice_id, dep).select_from(
        t.invoice_line.join(dep, (dep.c.company_id == t.invoice_line.c.company_id)
                            & (dep.c.id == t.invoice_line.c.deposit_invoice_id))).where(
        t.invoice_line.c.company_id == ctx.company_id,
        t.invoice_line.c.deposit_invoice_id.is_not(None)).order_by(
        t.invoice_line.c.invoice_id, t.invoice_line.c.line_no)).mappings()
    out: dict[str, list[dict]] = {}
    for r in rows:
        r = dict(r)
        invoice_id = r.pop("invoice_id")
        if invoice_id in wanted:
            out.setdefault(invoice_id, []).append(r)
    return out
