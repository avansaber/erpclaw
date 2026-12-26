"""An invoice made for another plugin, and the state of an invoice.

Another plugin makes an invoice through two services: `preview_make_invoice`
(a read: every check the write runs, writing nothing) and `make_invoice` (a
write, inside the approved card's commit). One input model: the customer by
id, 1 to 20 lines (an item line or an account line, each with its tax names,
with room for one account line alongside 20 item lines),
the dates, a creation discount (a percent or an amount), the id of the order
another program took outside the books, and the opening block for an opening
invoice. No currency (the books currency), no email, no draft, no order: every
made invoice is submitted.

The tax and the discount are the owner's own `create_invoice` math: the
discount is split over the line nets, the tax is worked out on the discounted
nets, and the invoice is stored through `create_invoice`, so the same lines
give the same total, posting and tax rows on both paths. An outside order id
is kept once per company: a second invoice for it is refused, in the preview
and again under the chain lock of the write.

An opening invoice posts on the books' start date against the temporary
opening account and keeps its original date, due date and old number; its
due date may be before the posting date.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator, model_validator
from sqlalchemy import select

from erpclaw_core import dimensions, ledger
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel, Shown
from erpclaw_core.items import item_allows
from erpclaw_core.makers import card_plugin
from erpclaw_core.money import fmt_qty, quantize, to_decimal
from erpclaw_core.previews import PostingLine, PreviewBase, TaxWord, card_rows_of

from . import discounts as d
from . import price_lists
from . import service as s
from . import stock_sales as ss
from .report_reads import _refunds_on_invoices, _sums, _take_off
from . import tables as t


class MakeLineIn(ServiceModel):
    """One line: an item line (`item_id` with its quantity and rate, or the
    item's rate) or an account line (`account_id` with its amount and text).
    Exactly one of the two ids."""
    item_id: str | None = None
    quantity: Decimal | None = None
    rate: Decimal | None = None
    account_id: str | None = None
    amount: Decimal | None = None
    note: str | None = Field(default=None, max_length=500)
    dimensions: dict[str, str] | None = None
    taxes: list[str] | None = Field(default=None, max_length=5)  # the line's tax names, as the tool takes them
    # An empty list of taxes says nothing, so "no tax" is its own field: true only when the person said that this
    # line has no tax.
    no_tax: bool = False
    label: str | None = Field(default=None, max_length=200)  # what the words call a line that has no item

    warehouse_id: str | None = None
    lot: str | None = None
    serial: str | None = None

    @field_validator("taxes", mode="before")
    @classmethod
    def _clean_taxes(cls, value):
        """Each name stripped, blanks dropped, and none at all when nothing is left, as the tool cleans them."""
        if not isinstance(value, list):
            return value
        kept = [n.strip() for n in value if isinstance(n, str) and n.strip()]
        return kept or None


class OpeningIn(ServiceModel):
    original_date: dt.date
    old_number: str = Field(min_length=1, max_length=40)

    @field_validator("old_number", mode="before")
    @classmethod
    def _strip_number(cls, value):
        return value.strip() if isinstance(value, str) else value


class MakeInvoiceIn(ServiceModel):
    customer_id: str
    lines: list[MakeLineIn] = Field(min_length=1, max_length=21)
    posting_date: dt.date | None = None
    due_date: dt.date | None = None
    opening: OpeningIn | None = None
    discount_percent: d.Percent | None = None  # a creation discount: a percent or an amount, never both
    discount_amount: d.DiscountText | None = None
    outside_order_id: str | None = Field(default=None, min_length=1, max_length=60)
    # Where the sale is made: at a till (with the taxes the till holds as a rule), in the web shop, or an invoice.
    place: Literal["invoice", "till", "shop"] = "invoice"
    place_taxes: list[str] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def _line_limit(self):
        if len(self.lines) == 21 and (
            self.opening is not None
            or sum(line.item_id is not None for line in self.lines) != 20
            or sum(line.account_id is not None for line in self.lines) != 1
        ):
            raise ValueError("An invoice takes up to 20 lines, or 20 item lines and one account line.")
        return self

    @field_validator("outside_order_id", mode="before")
    @classmethod
    def _strip_outside(cls, value):
        return value.strip() if isinstance(value, str) else value


class MakeInvoiceOut(PreviewBase):
    invoice_id: str | None  # none in the preview
    number: str | None  # none in the preview
    total: str  # exact decimal text
    posting_date: dt.date
    due_date: dt.date
    ask: list[TaxWord] = []  # doubts about the tax of a line: the caller's card asks for the owner's Yes
    tell: list[TaxWord] = []  # sentences about the tax of a line: the caller's card and answer carry them
    line_taxes: list[list[str]] = []  # the names of the taxes each line took, in line order


@dataclass
class _ResolvedLine:
    item: dict | None
    qty: Decimal  # the quantity, or the amount for an account line
    rate: Decimal | None  # item lines only
    entry: dict | None  # account lines only: {"account": row, "note": text or None}
    tags: dict | None  # the validated tags, kind name to value name, or None
    value_ids: list[str] = field(default_factory=list)


@dataclass
class _Resolved:
    customer: dict
    posting: dt.date
    due: dt.date
    opening: bool
    original: dt.date | None
    old: str | None
    lines: list[_ResolvedLine]
    priced: list
    total: Decimal  # what the customer owes: the net less the discount, plus the tax added on top
    clearing: dict | None  # the opening account in the opening mode
    wanted: list  # the stock lines to issue, in line order
    names: list[list[str]]  # each line's tax names, in line order
    discount_percent: Decimal | None  # the creation discount as stored: the percent, or none
    discount_amount: Decimal | None  # the money off, or none
    discounted: list[Decimal]  # each line's net less its share of the discount
    tax: s.InvoiceTax  # the lines' tax (an empty plan when no line names one)
    facts: s.TaxFacts | None = None  # what the tax app is told of each line besides its names; none when opening


def _authorize(ctx: Ctx, write: str) -> str:
    """The approved card's plugin, which must be sales or declare this write; its name is stored as the
    invoice's maker."""
    from erpclaw_core.plugins import declares_service

    plugin = card_plugin(ctx)
    if plugin is None or (plugin != "sales" and not declares_service(plugin, f"sales.{write}")):
        raise Refusal("An invoice is made only inside the commit of an approved card that declares it.",
                      "not_approved")
    return plugin


def _customer(ctx: Ctx, customer_id: str) -> dict:
    row = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == customer_id,
        m.party.c.kind == "customer")).mappings().first()
    if row is None:
        raise Refusal(f"{ctx.company_name} has no such customer.", "customer_unknown")
    return dict(row)


def _item(ctx: Ctx, item_id: str) -> dict:
    row = ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id == item_id)).mappings().first()
    if row is None:
        raise Refusal(f"{ctx.company_name} has no such item.", "item_unknown")
    return dict(row)


def _income_account(ctx: Ctx, account_id: str) -> dict:
    row = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().first()
    if row is None:
        raise Refusal(f"That account does not exist in {ctx.company_name}.", "account_unknown")
    account = dict(row)
    if account["is_group"] or account["frozen"] or account["root_type"] != "income":
        raise Refusal(f"{account['number']} {account['name']} is not a usable income account.",
                      "account_not_income")
    return account


def _line_tags(ctx: Ctx, n: int, mapping: dict | None) -> tuple[dict | None, list[str]]:
    """One line's tags validated (writing nothing), as stored names, with their value ids for the read set; a
    refusal names the line."""
    try:
        resolved = dimensions.validate(ctx, mapping)
    except Refusal as exc:
        raise Refusal(exc.message, exc.code, exc.options, field=f"lines.{n}.dimensions",
                      **exc.data) from None
    if not resolved:
        return None, []
    return {kind: row["name"] for kind, row in resolved.items()}, [row["id"] for row in resolved.values()]


OPENING_FIELDS = ("An opening invoice names no item, no account and no date; it posts against the temporary "
                  "opening account on the books' start.")


def _refuse_used_outside(ctx: Ctx, outside: str) -> None:
    """A second invoice for one outside order is refused, naming the invoice that billed it."""
    taken = ctx.conn.execute(select(t.invoice.c.number).where(
        t.invoice.c.company_id == ctx.company_id, t.invoice.c.outside_order_id == outside)).scalar_one_or_none()
    if taken is not None:
        raise Refusal(f"Outside order {outside} is already invoiced as {taken}.", "outside_order_used")


def _resolve(ctx: Ctx, inp: MakeInvoiceIn) -> _Resolved:
    """Everything both services need: the customer, the dates, each line resolved and priced, the creation
    discount split over the line nets and the tax worked out on the discounted nets, as `create_invoice`
    works them out when it stores the invoice."""
    customer = _customer(ctx, inp.customer_id)
    opening = inp.opening is not None
    clearing, original, old = None, None, None
    if opening:
        if inp.posting_date is not None or inp.discount_percent is not None or inp.discount_amount is not None \
                or inp.outside_order_id is not None:
            raise Refusal(OPENING_FIELDS, "opening_fields")
        original = inp.opening.original_date
        if original > ctx.today:
            raise Refusal("The original date can't be in the future.", "future_date")
        old = inp.opening.old_number
        taken = ctx.conn.execute(select(t.invoice.c.number).where(
            t.invoice.c.company_id == ctx.company_id, t.invoice.c.opening.is_(True),
            t.invoice.c.old_number == old, t.invoice.c.status != "cancelled").order_by(t.invoice.c.number).limit(1)
        ).scalars().first()
        if taken is not None:
            raise Refusal(f"{old} is already an opening invoice ({taken}).", "opening_number_taken")
        posting = setup.books_start(ctx)
        days = customer.get("payment_days")
        due = inp.due_date or (original + dt.timedelta(days=s.PAYMENT_TERMS_DAYS if days is None else days))
        clearing = ledger.account_by_type(ctx, "opening_clearing")
    else:
        if inp.outside_order_id is not None:
            _refuse_used_outside(ctx, inp.outside_order_id)
        posting = inp.posting_date or ctx.today
        if posting > ctx.today:
            raise Refusal("An invoice can't be dated in the future.", "future_date")
        if inp.due_date is not None:
            if inp.due_date < posting:
                raise Refusal("The due date can't be before the invoice date.", "due_before_invoice")
            due = inp.due_date
        else:
            due = s.invoice_due_date(customer, posting)
    resolved: list[_ResolvedLine] = []
    stock_fields = []
    for n, line in enumerate(inp.lines, 1):
        tags, value_ids = _line_tags(ctx, n, line.dimensions)
        stock = {name: getattr(line, name) for name in ("warehouse_id", "lot", "serial")
                 if getattr(line, name) is not None}
        if opening:
            if stock or line.item_id is not None or line.account_id is not None or line.quantity is not None \
                    or line.rate is not None or line.taxes is not None or line.no_tax or line.label:
                raise Refusal(OPENING_FIELDS, "opening_fields")
            note = line.note or f"Opening balance, {old} of {original:%d %b %Y}"
            amount = to_decimal(line.amount) if line.amount is not None else Decimal(0)
            resolved.append(_ResolvedLine(None, amount, None, {"account": clearing, "note": note}, tags,
                                          value_ids))
            continue
        if (line.item_id is None) == (line.account_id is None):
            raise Refusal(f"Line {n} names an item or an account, not both and not neither.", "line_kind")
        if line.item_id is not None:
            item = _item(ctx, line.item_id)
            item_allows(ctx, item, "sell", field=f"lines.{n}.item_id")
            if stock and not ss.is_stock(item):
                raise Refusal(f"Line {n} needs a stock item to name a warehouse, lot or serial.", "line_kind")
            if ss.is_stock(item):
                stock_fields.append((n, stock))
            qty = to_decimal(line.quantity) if line.quantity is not None else Decimal(0)
            # said rate, else the customer's list, else the item's own: the same rule as every sales document
            rate = (to_decimal(line.rate) if line.rate is not None
                    else price_lists.list_rate(ctx, customer["id"], item["id"])[0])
            resolved.append(_ResolvedLine(item, qty, rate, None, tags, value_ids))
        else:
            if stock:
                raise Refusal(f"Line {n} needs a stock item to name a warehouse, lot or serial.", "line_kind")
            account = _income_account(ctx, line.account_id)
            amount = to_decimal(line.amount) if line.amount is not None else Decimal(0)
            resolved.append(_ResolvedLine(None, amount, None, {"account": account, "note": line.note}, tags,
                                          value_ids))
    tuples = [(r.item, r.qty) for r in resolved]
    rates = [r.rate for r in resolved]
    priced, net = s.price_lines(ctx, tuples, rates, ctx.currency,
                                line_accounts=[r.entry for r in resolved])
    percent, money, total = d.creation_discount(ctx, net, inp.discount_percent, inp.discount_amount)
    discounted = [p.amount - share for p, share in zip(
        priced, s.split_discount(ctx, [p.amount for p in priced], money or Decimal(0)))]
    names = [list(line.taxes or []) for line in inp.lines]
    facts = None
    if not opening:
        facts = s.TaxFacts([line.no_tax for line in inp.lines],
                           ["said" if line.rate is not None else ("listed" if p.price_list else "own")
                            for line, p in zip(inp.lines, priced)],
                           place=inp.place, place_taxes=inp.place_taxes,
                           labels=[line.label for line in inp.lines])
    tax = s.plan_invoice_tax(ctx, customer["id"], priced, posting, discounted, names, facts=facts)
    if tax.by_tax:
        total = tax.total
    wanted = []
    for n, stock in stock_fields:
        line = resolved[n - 1]
        lot, serial = stock.get("lot"), stock.get("serial")
        source = ss.source(ctx, line.item, line.qty, warehouse_id=stock.get("warehouse_id"), lot=lot, serial=serial)
        wanted.append(ss.Issued(n, line.item, line.qty, source, ss.ZERO, lot=lot, serial=serial))
    return _Resolved(customer, posting, due, opening, original, old, resolved, priced, total, clearing, wanted,
                     names, percent, money, discounted, tax, facts)


def _read_set(ctx: Ctx, plan: _Resolved, stock_rows=(), tax_lines=()) -> list[list[str]]:
    """The rows the caller's card binds: the company, the period, the customer, each item, each account, each
    tag value, the stock rows a stock line read (the stock backstop refuses a commit whose card left them
    out), and the tax rows, as the invoice tool binds them: each tax rate worked out, the customer's exemption
    row when a line names a tax, and on the write path the stored tax lines."""
    rows: list[tuple[str, str]] = [("company", ctx.company_id),
                                   ("fiscal_period", ledger.find_period(ctx, plan.posting)["id"]),
                                   ("party", plan.customer["id"])]
    for r in plan.lines:
        if r.item is not None:
            rows.append(("item", r.item["id"]))
    for r in plan.lines:
        if r.entry is not None:
            rows.append(("account", r.entry["account"]["id"]))
    for r in plan.lines:
        rows.extend(("dimension_value", vid) for vid in r.value_ids)
    rows.extend(tuple(r) for r in stock_rows)
    rows.extend(("tax_line", i) for i in tax_lines)
    rows.extend(price_lists.price_read_rows(ctx, plan.customer["id"],
                                            [r.item["id"] for r in plan.lines if r.item is not None]))
    rows.extend(("tax_rate", i) for i in plan.tax.rate_ids)
    if any(plan.names) or (plan.facts is not None and plan.tax.on):  # an exemption decides the card
        exempt = s.exempt_row_id(ctx, plan.customer["id"])
        if exempt is not None:
            rows.append(("tax_exempt_party", exempt))
    if plan.facts is not None and plan.tax.on:  # what the items and the books hold decides a line that names none
        rows.extend(s.item_tax_row_ids(ctx, [r.item["id"] for r in plan.lines if r.item is not None]))
    seen, out = set(), []
    for row in rows:
        if row not in seen:
            seen.add(row)
            out.append([row[0], row[1]])
    return out


def posted_lines(ctx: Ctx, voucher_type: str, voucher_id: str) -> list:
    """A voucher's posting as it was written, line by line in its order."""
    posting = ledger.posting_for_voucher(ctx, voucher_type, voucher_id)
    rows = ctx.conn.execute(select(m.ledger_entry).where(
        m.ledger_entry.c.company_id == ctx.company_id,
        m.ledger_entry.c.posting_id == posting["id"]).order_by(m.ledger_entry.c.line_no)).mappings().all()
    return [ledger.Line(r["account_id"], debit=to_decimal(r["debit"]), credit=to_decimal(r["credit"]),
                        party_id=r["party_id"]) for r in rows]


def output_lines(ctx: Ctx, posted: list) -> list[dict]:
    """Each posting line for the output: the account number and name, debit, credit, party name."""
    accounts = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id,
        m.account.c.id.in_({ln.account_id for ln in posted}))).mappings()}
    parties: dict[str, str] = {}
    who = {ln.party_id for ln in posted if ln.party_id is not None}
    if who:
        parties = dict(ctx.conn.execute(select(m.party.c.id, m.party.c.name).where(
            m.party.c.company_id == ctx.company_id, m.party.c.id.in_(who))).all())
    return [PostingLine(account_number=accounts[ln.account_id]["number"],
                        account_name=accounts[ln.account_id]["name"],
                        debit=format(to_decimal(ln.debit), "f"),
                        credit=format(to_decimal(ln.credit), "f"),
                        party=parties.get(ln.party_id) or "").model_dump() for ln in posted]


def _card_rows(ctx: Ctx, plan: _Resolved) -> list[dict]:
    """The rows the caller's card shows: the customer, the dates, the old references of an opening invoice,
    the discount and each tax when there are any, in the tool's words, and the total."""
    sh = Shown(ctx.currency)  # each figure of a row is recorded with it, so the caller's card has them in order
    sh.line("Customer", plan.customer["name"])
    sh.line("Posting date", plan.posting.isoformat())
    sh.line("Due", plan.due.isoformat())
    if plan.opening:
        sh.line("Old number", plan.old or "")
        sh.line("Original date", plan.original.isoformat())
    if plan.discount_amount:
        money = f"{sh.amount(plan.discount_amount)} {ctx.currency}"
        sh.line("Discount", money if plan.discount_percent is None
                else f"{money} ({sh.quantity(fmt_qty(plan.discount_percent))}%)")
    if s.has_tax_rows(plan.tax):
        for item in s.by_tax_rows(plan.tax):  # a tax at 0% is a row of the card too, never of the books
            sh.line("Tax", f"{item['name']} on {sh.amount(item['base'])} = {sh.amount(item['amount'])}")
    elif plan.facts is not None and plan.tax.on:
        # The label "Tax" is a tax of the document: the callers split it and a receipt prints it.
        sh.line("No tax", s.NO_LINE_TAX)
    if plan.tax.notes is not None:
        for label, text in plan.tax.notes.rows:
            sh.line(label, text)
    sh.line("Total", f"{sh.amount(plan.total)} {ctx.currency}")
    return card_rows_of(sh.card())


def _posting_legs(ctx: Ctx, plan: _Resolved) -> list:
    """The invoice's own posting lines, as its submission writes them: the receivable for the total, each
    line's credit at its tax base (its discounted net when untaxed), and one output-tax credit per tax."""
    taxed = plan.tax.by_tax
    bases = s.sale_leg_bases(plan.discounted, plan.tax.by_no if taxed else None,
                             list(range(1, len(plan.lines) + 1))) or plan.discounted
    return s.invoice_posting_lines(ctx, plan.customer["id"], plan.total, plan.tax.untaxed if taxed else None,
                                   taxed or None,
                                   line_accounts=[r.entry["account"]["id"] if r.entry is not None else None
                                                  for r in plan.lines],
                                   line_tags=[r.tags for r in plan.lines], line_bases=bases)


def _words(notes: s.TaxNotes | None) -> dict:
    """What the tax app said about the choice of each line's tax: the doubts that ask, and the sentences that stand
    in the answer."""
    return {"ask": [] if notes is None else notes.ask, "tell": [] if notes is None else notes.tell}


def _line_taxes(plan: _Resolved) -> list[list[str]]:
    return [[item["name"] for item in plan.tax.by_no[n].taxes] if n in plan.tax.by_no else []
            for n in range(1, len(plan.lines) + 1)]


def preview_make_invoice(ctx: Ctx, inp: MakeInvoiceIn) -> dict:
    """Every check the write runs, writing nothing: the figures, the posting lines and the rows to bind."""
    plan = _resolve(ctx, inp)
    stock = ss.preview_issue(ctx, "sales_invoice", plan.posting, plan.wanted)
    clean = ledger.check_post(ctx, plan.posting, "sales_invoice", None, _posting_legs(ctx, plan) + stock.lines)
    return {"invoice_id": None, "number": None, "total": format(plan.total, "f"),
            "posting_date": plan.posting.isoformat(), "due_date": plan.due.isoformat(),
            "lines": output_lines(ctx, clean), "read_set": _read_set(ctx, plan, stock.read_set),
            "card_rows": _card_rows(ctx, plan), "line_taxes": _line_taxes(plan), **_words(plan.tax.notes)}


def make_invoice(ctx: Ctx, inp: MakeInvoiceIn) -> dict:
    """Make the invoice, submitted at once: resolve, check and price, then create it with the approved card's
    plugin as its maker, its discount, its lines' taxes and its outside order id. The chain head is taken
    first, so an old number and an outside order id are checked under the lock that every posting of these
    books takes."""
    maker = _authorize(ctx, "make_invoice")
    ledger.lock_chain(ctx)
    plan = _resolve(ctx, inp)
    stock = ss.preview_issue(ctx, "sales_invoice", plan.posting, plan.wanted)
    by_key = {i.key: i for i in plan.wanted}
    stock_fields = [ss.named_fields(lot=by_key[n].lot, serial=by_key[n].serial) if n in by_key else {}
                    for n in range(1, len(plan.lines) + 1)]
    created = s.create_invoice(
        ctx, plan.customer, [(r.item, r.qty) for r in plan.lines], plan.posting, submit=True,
        operation_key=None,
        warehouses=[by_key[n].source.warehouse if n in by_key else None for n in range(1, len(plan.lines) + 1)],
        rates=[r.rate for r in plan.lines], line_accounts=[r.entry for r in plan.lines],
        tags=[r.tags for r in plan.lines], due=plan.due,
        opening={"original_date": plan.original, "old_number": plan.old} if plan.opening else None,
        made_by=maker, discount_percent=inp.discount_percent, discount_amount=inp.discount_amount,
        line_taxes=plan.names, outside_order_id=inp.outside_order_id, stock_fields=stock_fields,
        tax_facts=plan.facts)
    stored = s.read_stored_tax(ctx, "sales_invoice", created["id"], to_decimal(created["total"]))
    return {"invoice_id": created["id"], "number": created["number"], "total": format(plan.total, "f"),
            "posting_date": plan.posting.isoformat(), "due_date": plan.due.isoformat(),
            "lines": output_lines(ctx, posted_lines(ctx, "sales_invoice", created["id"])),
            "read_set": _read_set(ctx, plan, stock.read_set, stored.stored_ids if stored is not None else ()),
            "card_rows": _card_rows(ctx, plan), "line_taxes": _line_taxes(plan), **_words(created["tax_notes"])}


class InvoiceStateIn(ServiceModel):
    """One invoice, by its id or by its number, exactly one of the two. A number matches by plain
    equality, as a caller that holds the issued number reads it."""
    invoice_id: str | None = None
    number: str | None = None

    @model_validator(mode="after")
    def _exactly_one(self):
        if (self.invoice_id is None) == (self.number is None):
            raise ValueError("name the invoice by invoice_id or by number, not both and not neither")
        return self


class InvoicePaymentRow(ServiceModel):
    """One standing payment on the invoice: what it took, and the account it went into. `left` is what of it can
    still go back as a refund for this invoice: its money ahead and its part here, less what went back from it
    there. A payment with nothing left is not offered for a refund."""
    number: str
    date: dt.date
    amount: str
    currency: str
    rate: str | None = None
    account_id: str
    account_number: str
    left: str = "0.00"


class InvoiceRefundRow(ServiceModel):
    """Money given back on the invoice that stands: its refund, the payment it came from, the day and the sum."""
    number: str
    payment: str
    date: dt.date
    amount: str


class InvoiceCreditNoteRow(ServiceModel):
    number: str
    date: dt.date
    amount: str


class InvoiceDatedAmountRow(ServiceModel):
    """A discount or a write-off against the invoice: they carry no number."""
    date: dt.date
    amount: str


class InvoiceStateOut(ServiceModel):
    number: str
    status: str
    total: str
    outstanding: str
    opening: bool
    made_by: str | None = None
    paid: str  # what stands paid: the payments, less the money given back on the invoice
    given_back: str = "0.00"
    credited: str
    discounted: str
    written_off: str
    payments: list[InvoicePaymentRow] = Field(default_factory=list)
    refunds: list[InvoiceRefundRow] = Field(default_factory=list)
    credit_notes: list[InvoiceCreditNoteRow] = Field(default_factory=list)
    discounts: list[InvoiceDatedAmountRow] = Field(default_factory=list)
    write_offs: list[InvoiceDatedAmountRow] = Field(default_factory=list)


def _payment_account(ctx: Ctx, payment_id: str, cache: dict[str, tuple[str, str]]) -> tuple[str, str]:
    """The account a payment went into: line 1 of its `sales_payment` posting, the bank debit."""
    if payment_id not in cache:
        posting = ledger.posting_for_voucher(ctx, "sales_payment", payment_id)
        account_id = ctx.conn.execute(select(m.ledger_entry.c.account_id).where(
            m.ledger_entry.c.company_id == ctx.company_id,
            m.ledger_entry.c.posting_id == posting["id"]).order_by(
            m.ledger_entry.c.line_no)).scalars().first()
        number = ctx.conn.execute(select(m.account.c.number).where(
            m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).scalar_one()
        cache[payment_id] = (account_id, number)
    return cache[payment_id]


def _standing_on_invoice(ctx: Ctx, invoice_id: str, as_of: dt.date) -> list[dict]:
    """The invoice's own allocations, each with its payment, of the payments that stood on the day: received and
    posted by then and not reversed by then. Only this invoice's rows are read, however many the books hold."""
    a, pay = t.allocation, t.payment
    posted, original, reversal = m.posting.alias("posted"), m.posting.alias("original"), m.posting.alias("reversal")
    return [dict(r) for r in ctx.conn.execute(select(
        a.c.payment_id, a.c.invoice_id, a.c.amount, a.c.functional_amount, pay.c.number, pay.c.posting_date,
        pay.c.currency, pay.c.rate).select_from(a.join(
            pay, (pay.c.company_id == a.c.company_id) & (pay.c.id == a.c.payment_id))).where(
        a.c.company_id == ctx.company_id, a.c.invoice_id == invoice_id, pay.c.posting_date <= as_of,
        select(posted.c.id).where(
            posted.c.company_id == ctx.company_id, posted.c.voucher_type == "sales_payment",
            posted.c.voucher_id == pay.c.id, posted.c.posting_date <= as_of).exists(),
        ~select(reversal.c.id).select_from(original.join(
            reversal, (reversal.c.company_id == original.c.company_id)
            & (reversal.c.reverses_posting_id == original.c.id))).where(
            original.c.company_id == ctx.company_id, original.c.voucher_type == "sales_payment",
            original.c.voucher_id == pay.c.id, reversal.c.posting_date <= as_of).exists())).mappings()]


def invoice_state(ctx: Ctx, inp: InvoiceStateIn) -> dict:
    """One invoice's state: number, status, figures, opening mark and maker, and what stood against
    it today: the payments standing on it and the credit notes, discounts and write-offs that took
    its amount down, each with its sum."""
    if inp.invoice_id is not None:
        inv = ctx.conn.execute(select(t.invoice).where(
            t.invoice.c.company_id == ctx.company_id, t.invoice.c.id == inp.invoice_id)).mappings().first()
    else:
        inv = ctx.conn.execute(select(t.invoice).where(
            t.invoice.c.company_id == ctx.company_id, t.invoice.c.number == inp.number)).mappings().first()
    if inv is None:
        raise Refusal("That invoice does not exist in this company.", "invoice_unknown")
    currency = inv["currency"] or ctx.currency

    def figure(value) -> str:
        return format(quantize(to_decimal(value), currency), "f")

    paid_rows = _standing_on_invoice(ctx, inv["id"], ctx.today)
    given = _refunds_on_invoices(ctx, ctx.today, invoice_id=inv["id"])
    stood = _sums({inv["id"]}, paid_rows, given)
    rows = _take_off(ctx, ctx.today, stood, only=inv["id"])
    against = stood[inv["id"]]
    accounts: dict[str, tuple[str, str]] = {}
    standing = []
    ahead = {r["id"]: to_decimal(r["unallocated"]) for r in ctx.conn.execute(select(
        t.payment.c.id, t.payment.c.unallocated).where(
        t.payment.c.company_id == ctx.company_id,
        t.payment.c.id.in_([p["payment_id"] for p in paid_rows]))).mappings()} if paid_rows else {}
    numbers = {r["id"]: r["number"] for r in ctx.conn.execute(select(t.payment.c.id, t.payment.c.number).where(
        t.payment.c.company_id == ctx.company_id,
        t.payment.c.id.in_({g["payment_id"] for g in given}))).mappings()} if given else {}
    for pay in paid_rows:
        account_id, account_number = _payment_account(ctx, pay["payment_id"], accounts)
        here = to_decimal(pay["amount"]) - sum(
            (to_decimal(g["amount"]) for g in given if g["payment_id"] == pay["payment_id"]), Decimal(0))
        standing.append({"number": pay["number"], "date": pay["posting_date"].isoformat(),
                         "amount": figure(pay["amount"]), "currency": pay["currency"] or ctx.currency,
                         "rate": None if pay["rate"] is None else format(to_decimal(pay["rate"]), "f"),
                         "account_id": account_id, "account_number": account_number,
                         "left": figure(max(here, Decimal(0)) + ahead.get(pay["payment_id"], Decimal(0)))})
    standing.sort(key=lambda row: (row["date"], row["number"]))
    return {"number": inv["number"], "status": inv["status"],
            "total": format(to_decimal(inv["total"]), "f"),
            "outstanding": format(to_decimal(inv["outstanding"]), "f"), "opening": bool(inv["opening"]),
            "made_by": inv["made_by"], "paid": figure(against["paid"]),
            "given_back": figure(against["given_back"]),
            "refunds": [{"number": row["number"], "payment": numbers.get(row["payment_id"], ""),
                         "date": row["posting_date"].isoformat(), "amount": figure(row["amount"])}
                        for row in given],
            "credited": figure(against["credited"]), "discounted": figure(against["discounted"]),
            "written_off": figure(against["written_off"]), "payments": standing,
            "credit_notes": [{"number": row["number"], "date": row["posting_date"].isoformat(),
                              "amount": figure(row["amount"])} for row in rows["credit_notes"]],
            "discounts": [{"date": row["posting_date"].isoformat(), "amount": figure(row["amount"])}
                          for row in rows["discounts"]],
            "write_offs": [{"date": row["posting_date"].isoformat(), "amount": figure(row["amount"])}
                           for row in rows["write_offs"]]}


PREVIEW_MAKE_INVOICE = Service("preview_make_invoice", "read", MakeInvoiceIn, MakeInvoiceOut,
                               preview_make_invoice)
MAKE_INVOICE = Service("make_invoice", "write", MakeInvoiceIn, MakeInvoiceOut, make_invoice)
INVOICE_STATE = Service("invoice_state", "read", InvoiceStateIn, InvoiceStateOut, invoice_state)
