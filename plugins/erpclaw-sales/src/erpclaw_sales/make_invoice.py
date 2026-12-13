"""An invoice made for another plugin, and the state of an invoice.

Another plugin makes an invoice through two services: `preview_make_invoice`
(a read: every check the write runs, writing nothing) and `make_invoice` (a
write, inside the approved card's commit). One input model: the customer by
id, 1 to 20 lines (an item line or an account line), the dates, and the
opening block for an opening invoice. No currency (the books currency), no
discount, no tax, no email, no draft, no order: every made invoice is
submitted.

An opening invoice posts on the books' start date against the temporary
opening account and keeps its original date, due date and old number; its
due date may be before the posting date.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import Field, field_validator, model_validator
from sqlalchemy import select

from erpclaw_core import dimensions, ledger
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.items import item_allows
from erpclaw_core.makers import card_plugin
from erpclaw_core.money import quantize, to_decimal
from erpclaw_core.previews import CardRow, PostingLine, PreviewBase

from . import service as s
from . import stock_sales as ss
from .report_reads import _payments, _stood_against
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


class OpeningIn(ServiceModel):
    original_date: dt.date
    old_number: str = Field(min_length=1, max_length=40)

    @field_validator("old_number", mode="before")
    @classmethod
    def _strip_number(cls, value):
        return value.strip() if isinstance(value, str) else value


class MakeInvoiceIn(ServiceModel):
    customer_id: str
    lines: list[MakeLineIn] = Field(min_length=1, max_length=20)
    posting_date: dt.date | None = None
    due_date: dt.date | None = None
    opening: OpeningIn | None = None


class MakeInvoiceOut(PreviewBase):
    invoice_id: str | None  # none in the preview
    number: str | None  # none in the preview
    total: str  # exact decimal text
    posting_date: dt.date
    due_date: dt.date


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
    total: Decimal
    clearing: dict | None  # the opening account in the opening mode
    wanted: list  # the stock lines to issue, in line order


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


def _resolve(ctx: Ctx, inp: MakeInvoiceIn) -> _Resolved:
    """Everything both services need: the customer, the dates, each line resolved and priced."""
    customer = _customer(ctx, inp.customer_id)
    opening = inp.opening is not None
    clearing, original, old = None, None, None
    if opening:
        if inp.posting_date is not None:
            raise Refusal("An opening invoice names no item, no account and no date; it posts against the "
                          "temporary opening account on the books' start.", "opening_fields")
        original = inp.opening.original_date
        if original > ctx.today:
            raise Refusal("The original date can't be in the future.", "future_date")
        old = inp.opening.old_number
        taken = ctx.conn.execute(select(t.invoice.c.number).where(
            t.invoice.c.company_id == ctx.company_id, t.invoice.c.opening.is_(True),
            t.invoice.c.old_number == old)).scalar_one_or_none()
        if taken is not None:
            raise Refusal(f"{old} is already an opening invoice ({taken}).", "opening_number_taken")
        posting = setup.books_start(ctx)
        days = customer.get("payment_days")
        due = inp.due_date or (original + dt.timedelta(days=s.PAYMENT_TERMS_DAYS if days is None else days))
        clearing = ledger.account_by_type(ctx, "opening_clearing")
    else:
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
    for n, line in enumerate(inp.lines, 1):
        tags, value_ids = _line_tags(ctx, n, line.dimensions)
        if opening:
            if line.item_id is not None or line.account_id is not None or line.quantity is not None \
                    or line.rate is not None:
                raise Refusal("An opening invoice names no item, no account and no date; it posts against the "
                              "temporary opening account on the books' start.", "opening_fields")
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
            qty = to_decimal(line.quantity) if line.quantity is not None else Decimal(0)
            rate = to_decimal(line.rate) if line.rate is not None else to_decimal(item["standard_rate"])
            resolved.append(_ResolvedLine(item, qty, rate, None, tags, value_ids))
        else:
            account = _income_account(ctx, line.account_id)
            amount = to_decimal(line.amount) if line.amount is not None else Decimal(0)
            resolved.append(_ResolvedLine(None, amount, None, {"account": account, "note": line.note}, tags,
                                          value_ids))
    tuples = [(r.item, r.qty) for r in resolved]
    rates = [r.rate for r in resolved]
    priced, total = s.price_lines(ctx, tuples, rates, ctx.currency,
                                  line_accounts=[r.entry for r in resolved])
    wanted = [ss.Issued(n, r.item, r.qty, ss.source(ctx, r.item, r.qty), ss.ZERO)
              for n, r in enumerate(resolved, 1) if r.item is not None and ss.is_stock(r.item)]
    return _Resolved(customer, posting, due, opening, original, old, resolved, priced, total, clearing, wanted)


def _read_set(ctx: Ctx, plan: _Resolved, stock_rows=()) -> list[list[str]]:
    """The rows the caller's card binds: the company, the period, the customer, each item, each account, each
    tag value, and the stock rows a stock line read (the stock backstop refuses a commit whose card left them
    out)."""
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
    seen, out = set(), []
    for row in rows:
        if row not in seen:
            seen.add(row)
            out.append([row[0], row[1]])
    return out


def _output_lines(ctx: Ctx, plan: _Resolved, posted: list) -> list[dict]:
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
    and the total."""
    rows = [("Customer", plan.customer["name"]), ("Posting date", plan.posting.isoformat()),
            ("Due", plan.due.isoformat())]
    if plan.opening:
        rows += [("Old number", plan.old or ""), ("Original date", plan.original.isoformat())]
    rows.append(("Total", f"{format(plan.total, 'f')} {ctx.currency}"))
    return [CardRow(label=label, value=value).model_dump() for label, value in rows]


def preview_make_invoice(ctx: Ctx, inp: MakeInvoiceIn) -> dict:
    """Every check the write runs, writing nothing: the figures, the posting lines and the rows to bind."""
    plan = _resolve(ctx, inp)
    stock = ss.preview_issue(ctx, "sales_invoice", plan.posting, plan.wanted)
    legs = s.invoice_posting_lines(ctx, plan.customer["id"], plan.total, None, None,
                                  line_accounts=[r.entry["account"]["id"] if r.entry is not None else None
                                                 for r in plan.lines],
                                  line_tags=[r.tags for r in plan.lines],
                                  line_bases=[p.amount for p in plan.priced])
    clean = ledger.check_post(ctx, plan.posting, "sales_invoice", None, legs + stock.lines)
    return {"invoice_id": None, "number": None, "total": format(plan.total, "f"),
            "posting_date": plan.posting.isoformat(), "due_date": plan.due.isoformat(),
            "lines": _output_lines(ctx, plan, clean), "read_set": _read_set(ctx, plan, stock.read_set),
            "card_rows": _card_rows(ctx, plan)}


def make_invoice(ctx: Ctx, inp: MakeInvoiceIn) -> dict:
    """Make the invoice, submitted at once: resolve, check and price, then create it with the approved card's
    plugin as its maker. The chain head is taken first, so an old number is checked under the lock that every
    posting of these books takes."""
    maker = _authorize(ctx, "make_invoice")
    ledger.lock_chain(ctx)
    plan = _resolve(ctx, inp)
    stock = ss.preview_issue(ctx, "sales_invoice", plan.posting, plan.wanted)
    by_key = {i.key: i for i in plan.wanted}
    created = s.create_invoice(
        ctx, plan.customer, [(r.item, r.qty) for r in plan.lines], plan.posting, submit=True,
        operation_key=None,
        warehouses=[by_key[n].source.warehouse if n in by_key else None for n in range(1, len(plan.lines) + 1)],
        rates=[r.rate for r in plan.lines], line_accounts=[r.entry for r in plan.lines],
        tags=[r.tags for r in plan.lines], due=plan.due,
        opening={"original_date": plan.original, "old_number": plan.old} if plan.opening else None,
        made_by=maker)
    posting = ledger.posting_for_voucher(ctx, "sales_invoice", created["id"])
    rows = ctx.conn.execute(select(m.ledger_entry).where(
        m.ledger_entry.c.company_id == ctx.company_id,
        m.ledger_entry.c.posting_id == posting["id"]).order_by(m.ledger_entry.c.line_no)).mappings().all()
    posted = [ledger.Line(r["account_id"], debit=to_decimal(r["debit"]), credit=to_decimal(r["credit"]),
                          party_id=r["party_id"]) for r in rows]
    return {"invoice_id": created["id"], "number": created["number"], "total": format(plan.total, "f"),
            "posting_date": plan.posting.isoformat(), "due_date": plan.due.isoformat(),
            "lines": _output_lines(ctx, plan, posted), "read_set": _read_set(ctx, plan, stock.read_set),
            "card_rows": _card_rows(ctx, plan)}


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
    """One standing payment on the invoice: what it took, and the account it went into."""
    number: str
    date: dt.date
    amount: str
    currency: str
    rate: str | None = None
    account_id: str
    account_number: str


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
    paid: str
    credited: str
    discounted: str
    written_off: str
    payments: list[InvoicePaymentRow] = Field(default_factory=list)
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

    payments, live = _payments(ctx, ctx.today, None)
    stood, rows = _stood_against(ctx, ctx.today, [inv["id"]], live)
    against = stood[inv["id"]]
    accounts: dict[str, tuple[str, str]] = {}
    standing = []
    for alloc in rows["allocations"]:
        if alloc["invoice_id"] != inv["id"]:
            continue
        pay = payments[alloc["payment_id"]]
        account_id, account_number = _payment_account(ctx, alloc["payment_id"], accounts)
        standing.append({"number": pay["number"], "date": pay["posting_date"].isoformat(),
                         "amount": figure(alloc["amount"]), "currency": pay["currency"] or ctx.currency,
                         "rate": None if pay["rate"] is None else format(to_decimal(pay["rate"]), "f"),
                         "account_id": account_id, "account_number": account_number})
    standing.sort(key=lambda row: (row["date"], row["number"]))
    return {"number": inv["number"], "status": inv["status"],
            "total": format(to_decimal(inv["total"]), "f"),
            "outstanding": format(to_decimal(inv["outstanding"]), "f"), "opening": bool(inv["opening"]),
            "made_by": inv["made_by"], "paid": figure(against["paid"]),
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
