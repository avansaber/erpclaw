"""Turn an accepted quote into an invoice, at the quoted rates.

A Lost quote is refused, an expired quote is refused, the source must be
submitted and active, non-alternative rows are mapped, totals are recomputed
in exact decimal text.

The quote is read through `sales_quotes.get_estimate` and flipped through
`sales_quotes.mark_ordered`, which also records the conversion; the read-back
finds the quote by its invoice through `sales_quotes.invoice_estimate`. A
cancel of the invoice gives the quote back open, its link cleared, so it
converts again; the record stays. The invoice is written with
`service.create_invoice` at the quoted rates frozen: it never reprices at
today's list. The converted invoice is a home-currency invoice with no
discount and no custom rate (quotes carry none of these). A quote carries no tax: the converted invoice takes the tax
of each line as any invoice does (the person's words, `taxes` for every line or `no_tax`, else the tax of the item,
else the normal tax of the books), its approval amount is the total with tax, and a rate that the customer's list gave
when the quote was made is read as a list price.

Each deposit asked on the quote that stands (`deposits`) comes off the
converted invoice: one deduction line each, after the goods lines, mirroring
the deposit's stored line and tax rows. A quote holding a standing deposit
converts after its validity date, so the deposit never strands; it converts
only submitted (no draft holds a deduction line).
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from pydantic import Field, field_validator
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core import attachments as core_attachments
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.items import item_allows
from erpclaw_core.masters import customer_label
from erpclaw_core.money import fmt, fmt_qty, to_decimal
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import show_card_rows

from . import attachments as at
from . import service as s
from . import stock_sales as ss
from . import tables as t
from .invoices import TAX_IGNORED_NOTICE, _stored_notes

LOST_TEXT = "Cannot convert a Lost quote."
EXPIRED_TEXT = "Validity period of this quote has ended."
DRAFT_BOOKS = "Nothing posts to the books until the draft is submitted."


def _money(sh: Shown, v: Decimal, what: str | None = None, of: str | None = None) -> str:
    return f"{sh.amount(v, what, of)} {sh.currency}"


def _invoice_number(ctx: Ctx, stored: str | None) -> str | None:
    """The stored invoice link as its number, for owner-facing words."""
    if not stored:
        return stored
    rows = [dict(r) for r in ctx.conn.execute(select(
        t.invoice.c.id, t.invoice.c.number).where(
        t.invoice.c.company_id == ctx.company_id)).mappings()]
    for r in rows:
        if r["id"] == stored:
            return r["number"]
    for r in rows:
        if r["number"].upper() == stored.strip().upper():
            return r["number"]
    return stored


def _get_quote(ctx: Ctx, said: str) -> dict:
    """The quote through the sales_quotes service (estimate_unknown passes through)."""
    return call_service(ctx, "sales", "sales_quotes.get_estimate", {"estimate_id": said})


@dataclass
class ConvertPlan:
    """Everything the conversion will write, worked out from the books: the
    card shows it, the read set names its rows and the commit writes it again
    under its locks (so a change refuses or supersedes the card)."""
    quote: dict
    customer: dict
    items: list[dict]
    lines: list[tuple[dict, Decimal]]
    rates: list[Decimal]
    priced: list
    total: Decimal
    stock: ss.StockPlan
    netted: list = field(default_factory=list)  # the standing deposits it takes off (deposits.Netted)
    net: Decimal = Decimal(0)  # the lines' amounts, before tax
    names: list = field(default_factory=list)  # each line's tax names, in line order
    facts: s.TaxFacts | None = None  # what the tax app is told of each line besides its names
    tax: s.InvoiceTax | None = None  # the goods' tax
    merged: s.InvoiceTax | None = None  # the goods' tax with the deposits' stored taxes after it (deposits only)


def refuse_closed(ctx: Ctx, quote: dict, *, deposit_held: bool = False) -> None:
    """A quote takes a conversion or a deposit only while open, not lost and still valid; a quote holding a
    standing deposit (`deposit_held`) converts after its validity date too."""
    if quote["status"] == "ordered" or quote["converted_invoice_id"]:
        inv = _invoice_number(ctx, quote["converted_invoice_id"])
        raise Refusal(f"Already converted to {inv}.", "estimate_ordered")
    if quote["status"] == "lost":
        raise Refusal(LOST_TEXT, "estimate_lost")
    if quote["status"] != "open":
        raise Refusal(LOST_TEXT, "estimate_lost")
    valid_till = dt.date.fromisoformat(quote["valid_till"])
    if valid_till < ctx.today and not deposit_held:
        raise Refusal(EXPIRED_TEXT, "estimate_expired")


def _customer(ctx: Ctx, quote: dict) -> dict:
    cust = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id,
        m.party.c.id == quote["customer_id"])).mappings().first()
    if cust is None:
        raise Refusal(f"I can't find a customer called '{quote['customer']}'.",
                      "customer_unknown")
    return dict(cust)


def _resolve_convert(ctx: Ctx, inp: ConvertEstimate) -> ConvertPlan:
    """The quote as an invoice: open, still valid, no link; customer and items
    still exist; quoted rates frozen; total recomputed as the sum, less each
    standing deposit's total."""
    from . import deposits as dp

    quote = _get_quote(ctx, inp.estimate)
    netted = [] if quote["status"] != "open" or quote["converted_invoice_id"] else dp.deductions_for(
        ctx, quote["id"])
    refuse_closed(ctx, quote, deposit_held=bool(netted))
    if netted and not inp.submit:
        raise Refusal(f"{quote['number']} holds a deposit, so it converts only to a submitted invoice "
                      "that takes the deposit off.", "deposit_needs_submit", field="submit")
    customer = _customer(ctx, quote)
    item_ids = [ln["item_id"] for ln in quote["lines"]]
    found = {r["id"]: dict(r) for r in ctx.conn.execute(select(m.item).where(
        m.item.c.company_id == ctx.company_id,
        m.item.c.id.in_(item_ids))).mappings()} if item_ids else {}
    items: list[dict] = []
    for ln in quote["lines"]:
        item = found.get(ln["item_id"])
        if item is None:
            raise Refusal(f"I can't find an item called '{ln['item']}'.",
                          "item_unknown")
        item_allows(ctx, item, "sell")
        items.append(item)
    qtys = [to_decimal(ln["quantity"]) for ln in quote["lines"]]
    rates = [to_decimal(ln["rate"]) for ln in quote["lines"]]
    lines = list(zip(items, qtys))
    ss.guard(ctx, items)
    priced, net = s.price_lines(ctx, lines, rates)
    amounts = [p.amount for p in priced]
    names = [[] if inp.no_tax else list(inp.taxes or []) for _ in priced]
    facts = s.TaxFacts([inp.no_tax] * len(priced), [s.kept_price_from(ln.get("listed")) for ln in quote["lines"]],
                       "quote")
    tax = s.plan_invoice_tax(ctx, customer["id"], priced, ctx.today, amounts, names, ctx.currency, facts)
    total = tax.total if tax.by_tax else net  # what the goods come to, with their tax
    if netted:
        _name_the_goods(tax.notes)
    held = sum((to_decimal(n.invoice["total"]) for n in netted), Decimal(0))
    if netted and held >= total:
        raise Refusal(f"The deposits on {quote['number']} come to {fmt(held, ctx.currency)} {ctx.currency}, "
                      f"not below the quote total of {fmt(total, ctx.currency)} {ctx.currency}.",
                      "deposits_exceed_total")
    merged = None
    if netted:
        merged = s.merge_deductions(ctx, tax, amounts, total, [n.deduction for n in netted])
        total = merged.total  # what the invoice owes once the deposits are off
    stock = ss.StockPlan()
    if inp.submit:
        wanted = [ss.Issued(k, item, qty, ss.source(ctx, item, qty), ss.ZERO)
                  for k, (item, qty) in enumerate(lines) if ss.is_stock(item)]
        stock = ss.preview_issue(ctx, "sales_invoice", ctx.today, wanted)
    return ConvertPlan(quote, customer, items, lines, rates, priced, total, stock, netted, net, names, facts, tax,
                       merged)


def _name_the_goods(notes: s.TaxNotes | None) -> None:
    """With deposits coming off, the sum that a told sentence gives is that of the goods, not of the invoice."""
    for word in () if notes is None else notes.tell:
        if word["code"] == "more_than_kept":
            word["text"] = word["text"].replace(" this invoice is ", " the goods are ")


def _stock_books(sh: Shown, ctx: Ctx, lines: list) -> None:
    """The stock lines of a posting as the card shows them."""
    for ln in lines:
        acc = ctx.conn.execute(select(m.account).where(
            m.account.c.id == ln.account_id)).mappings().one()
        debit = ln.debit > 0
        sign = "+" if debit == (acc["normal_side"] == "debit") else "-"
        sh.book(f"{acc['name']} ({acc['number']}) {sign}{sh.amount(ln.debit if debit else ln.credit)}")


def _stock_lines(sh: Shown, plan: ss.StockPlan) -> None:
    for i in plan.issued:
        sh.line("From", f"{i.source.name} ({fmt_qty(i.source.held)} on hand)")
        cost = f"Cost of goods sold {_money(sh, i.cost)}"
        sh.line("Cost", f"{cost} ({i.note})" if i.note else cost)
        show_card_rows(sh, i.card_rows)


def _followed_files(ctx: Ctx, estimate_id: str) -> list[dict]:
    """The estimate's files marked to follow a conversion, still kept."""
    return [f for f in core_attachments.files_for(ctx, "sales_estimate", estimate_id)
            if f["copy_to_invoice"]]


def preview_convert(ctx: Ctx, inp: ConvertEstimate) -> Preview:
    plan = _resolve_convert(ctx, inp)
    quote, cust, priced, total = plan.quote, plan.customer, plan.priced, plan.total
    follows = _followed_files(ctx, quote["id"])
    sh = Shown(ctx.currency)
    sh.line("Quote", quote["number"])
    sh.line("Customer", customer_label(ctx, cust))
    s.show_tax_asks(sh, plan.tax.notes, home=True)
    by_line = {i.key: i for i in plan.stock.issued}
    for k, p in enumerate(priced):
        value = f"{fmt_qty(p.quantity)} x {p.item['name']} @ {sh.unit_price(p.rate)} = {sh.amount(p.amount)}"
        slot = plan.tax.by_no.get(k + 1)
        for item in slot.taxes if slot is not None else []:
            value += f" plus {item['name']} {sh.amount(item['amount'])}"
        sh.line("Item", value)
        if k in by_line:
            _stock_lines(sh, ss.StockPlan([by_line[k]]))
    netted_tax, netted_posting = None, []
    if plan.netted:
        netted_tax, netted_posting = s.netted_posting(ctx, cust["id"], [p.amount for p in priced], plan.net,
                                                      [n.deduction for n in plan.netted], plan.tax)
        for n in plan.netted:
            text = f"{n.invoice['number']}: {sh.amount(n.deduction.amount)}"
            for item in n.deduction.taxed.taxes:
                text += f" plus {item['name']} {sh.amount(item['amount'])}"
            sh.line("Less deposit", text)
    shown_tax = netted_tax or plan.tax
    if inp.no_tax and not s.has_tax_rows(shown_tax):
        sh.line("Tax", TAX_IGNORED_NOTICE)
    elif s.has_tax_rows(shown_tax):
        if shown_tax.by_tax:
            sh.line("Untaxed", f"{sh.amount(shown_tax.untaxed)} {sh.currency}")
        for item in s.by_tax_rows(shown_tax):  # a tax at 0% is a row of the card too, never of the books
            sh.line("Tax", f"{item['name']} on {sh.amount(item['base'])} = {sh.amount(item['amount'])}")
    elif plan.tax.on:  # the same row under the same condition as a new invoice
        sh.line("Tax", s.NO_LINE_TAX)
    s.show_tax_notes(sh, plan.tax.notes, home=True)
    sh.line("Total", _money(sh, total))
    sh.line("Date", f"{ctx.today:%d %b %Y}")
    sh.line("Due", f"{s.invoice_due_date(cust, ctx.today):%d %b %Y}")
    for f in follows:
        sh.line("File follows", at.file_text(f["name"], f["size"], f["media_type"]))
    if inp.submit and plan.netted:
        from . import deposits as dp

        ledger.check_post(ctx, ctx.today, "sales_invoice", None, netted_posting + plan.stock.lines)
        dp.posting_books(sh, ctx, netted_posting, cust)
        _stock_books(sh, ctx, plan.stock.lines)
        sh.title("Convert a quote to an invoice")
    elif inp.submit:
        if plan.tax.by_tax:
            amounts = [p.amount for p in priced]
            bases = s.sale_leg_bases(amounts, plan.tax.by_no, list(range(1, len(amounts) + 1))) or amounts
            posting = s.invoice_posting_lines(ctx, cust["id"], total, plan.tax.untaxed, plan.tax.by_tax,
                                              line_bases=bases, line_tags=[None] * len(amounts),
                                              line_accounts=[None] * len(amounts))
        else:
            posting = s.invoice_posting_lines(ctx, cust["id"], total)
        ledger.check_post(ctx, ctx.today, "sales_invoice", None,
                          posting + plan.stock.lines)
        sh.book(f"Accounts Receivable ({cust['name']}) +{sh.amount(total)}")
        sh.book(f"Sales +{sh.amount(plan.tax.untaxed if plan.tax.by_tax else total)}")
        for item in plan.tax.by_tax:
            sh.book(f"{item['name']} +{sh.amount(item['amount'])}")
        _stock_books(sh, ctx, plan.stock.lines)
        sh.title("Convert a quote to an invoice")
    else:
        sh.book(DRAFT_BOOKS)
        sh.title("Convert a quote to an invoice")
    ctx.extra["sales_convert_files"] = [
        {"id": f["id"], "file_id": f["file_id"], "name": f["name"], "media_type": f["media_type"],
         "size": f["size"], "sha256": f["sha256"]} for f in follows]
    unbilled = _unbilled_orders(ctx, plan)
    ss.warn_second_issue(sh, ctx, cust["id"], unbilled)
    token = state_token(quote["id"], quote["status"], quote["total"], quote["valid_till"],
                   quote["converted_invoice_id"], cust["id"], ctx.today, total,
                   *[(ln["item_id"], ln["quantity"], ln["rate"]) for ln in quote["lines"]],
                   *[(p.item["id"], p.rate, p.quantity) for p in priced],
                   plan.tax.on, *[(n, item["tax_id"], item["base"], item["amount"])
                                  for n, slot in sorted(plan.tax.by_no.items()) for item in slot.taxes],
                   *_tax_word_texts(plan.tax),
                   *[(i.key, i.source.warehouse, i.cost) for i in plan.stock.issued],
                   *[(f["id"], f["file_id"], f["sha256"]) for f in follows],
                   *[_netted_token(n) for n in plan.netted])
    # the approval amount: the converted invoice's total, with its tax, in the books currency
    return Preview(sh.card(), token, needs=ApprovalNeeds(amount=total),
                   policy_class=ss.card_class(unbilled, plan.tax.notes and plan.tax.notes.ask))


def _tax_word_texts(tax: s.InvoiceTax) -> list[str]:
    """The words about the choice of the tax, for the state a card was made from."""
    notes = tax.notes
    return [] if notes is None else [w["text"] for w in (*notes.ask, *notes.tell)] + [r[1] for r in notes.rows]


def _unbilled_orders(ctx: Ctx, plan: ConvertPlan) -> tuple[ss.Unbilled, ...]:
    """The sales orders whose delivered goods the conversion issues again (a draft issues none)."""
    return ss.unbilled_orders(ctx, plan.customer["id"], {i.item["id"]: i.item["name"] for i in plan.stock.issued})


def _netted_token(n) -> tuple:
    """A standing deposit as the convert card read it: its invoice, its line and its tax rows."""
    d = n.deduction
    return (n.invoice["id"], n.invoice["status"], n.invoice["total"], n.line["id"], n.line["amount"],
            n.line["account_id"], *n.tax_ids,
            *[(item["tax_id"], item["base"], item["amount"]) for item in d.taxed.taxes])


def _tax_rows(ctx: Ctx, plan: ConvertPlan) -> list[tuple[str, str]]:
    """The rows that decide the tax of the lines: the tax rates taken, the customer's exemption, and the rows that
    hold what the items and the books hold, so a card waiting on them ends when one changes."""
    rows = [("tax_rate", tid) for tid in plan.tax.rate_ids]
    if any(plan.names) or plan.tax.on:
        exempt = s.exempt_row_id(ctx, plan.customer["id"])
        if exempt is not None:
            rows.append(("tax_exempt_party", exempt))
    if plan.tax.on:
        rows += s.item_tax_row_ids(ctx, [item["id"] for item in plan.items])
    return rows


def read_set_convert(ctx: Ctx, inp: ConvertEstimate) -> list[tuple[str, str]]:
    plan = _resolve_convert(ctx, inp)
    return [("company", ctx.company_id), ("party", plan.customer["id"]), *_tax_rows(ctx, plan),
            ("fiscal_period", ledger.find_period(ctx, ctx.today)["id"]),
            ("sales_estimate", plan.quote["id"]),
            *[("sales_estimate_line", ln["id"]) for ln in plan.quote["lines"]],
            *[("item", item["id"]) for item in plan.items],
            *[("attachment", f["id"]) for f in _followed_files(ctx, plan.quote["id"])],
            *plan.stock.read_set,
            *[("sales_order", found.order_id) for found in _unbilled_orders(ctx, plan)],
            *[row for n in plan.netted for row in (
                ("sales_invoice", n.invoice["id"]), ("sales_invoice_line", n.line["id"]),
                *[("tax_line", i) for i in n.tax_ids])]]


def _converted_result(ctx: Ctx, estimate_number: str, invoice_number: str,
                      customer: str, total: Decimal, due, submitted: bool,
                      notes: s.TaxNotes | None = None) -> Result:
    """The answer of a converted quote. The sentences of the choice of the tax that are told stand after the
    sentence of the conversion, as for any invoice."""
    sh = Shown(ctx.currency)
    shown = _money(sh, total, "total", invoice_number)
    kind = "invoice" if submitted else "draft invoice"
    text = (f"Converted quote {estimate_number} to {kind} {invoice_number} "
            f"for {customer}: {shown}, due {due:%d %b %Y}.")
    data = {"number": invoice_number, "total": str(total)}
    words, figures = s.answer_tax_words(sh, notes, ctx.currency, invoice_number)
    if words:
        text += f" {words}"
        data["tax_notes"] = [w["text"] for w in notes.tell]
    return Result(text, data, [shown, *figures], sh.amounts)


def commit_convert(ctx: Ctx, inp: ConvertEstimate, key: str) -> Result:
    plan = _resolve_convert(ctx, inp)
    r = s.create_invoice(ctx, plan.customer, plan.lines, ctx.today, submit=inp.submit, operation_key=key,
                         rates=plan.rates, line_taxes=plan.names, tax_facts=plan.facts,
                         deductions=[n.deduction for n in plan.netted] or None)
    follows = list(ctx.extra.get("sales_convert_files") or [])
    if follows:
        at.copy_files(ctx, person=ctx.actor, rows=follows, to_type="sales_invoice", to_id=r["id"],
                      operation_key=key)
    ordered = {"estimate_id": plan.quote["id"], "invoice_id": r["id"]}
    if plan.netted:
        ordered["deposit_held"] = True
    call_service(ctx, "sales", "sales_quotes.mark_ordered", ordered)
    if plan.netted:
        _name_the_goods(r["tax_notes"])
    return _converted_result(ctx, plan.quote["number"], r["number"],
                             plan.customer["name"], r["total"], r["due"],
                             r["submitted"], r["tax_notes"])


def convert_by_key(ctx: Ctx, key: str) -> Result | None:
    r = ctx.conn.execute(select(t.invoice).where(
        t.invoice.c.operation_key == key)).mappings().first()
    if r is None:
        return None
    r = dict(r)
    # The quote through the quotes plugin, by the record of the conversion (sales_estimate_conversion), which
    # outlives the link that a cancel of the invoice clears.
    est_number = call_service(ctx, "sales", "sales_quotes.invoice_estimate",
                              {"invoice_id": r["id"], "invoice_number": r["number"]})["number"]
    if est_number is None:
        return None
    return _converted_result(ctx, est_number, r["number"],
                             s.customer_name(ctx, r["customer_id"]),
                             r["total"], r["due_date"], r["status"] != "draft", _stored_notes(ctx, r))


class ConvertEstimate(Input):
    estimate: str = Field(description="The quote number, e.g. EST-2026-00001.",
                          max_length=30)
    submit: bool = Field(default=True,
                         description="false only if the owner asked for a draft.")
    taxes: list[str] | None = Field(
        default=None, max_length=5, exclude_if=ss.not_named,
        description=("The taxes on every line of the quote, each exactly as the owner said it, e.g. VAT. Leave out "
                     "when the owner named no tax: each item then takes the tax it holds, else the normal tax of "
                     "the books."))
    no_tax: bool = Field(default=False, exclude_if=ss.not_named,
                         description="true only when the owner said the invoice has no tax.")

    @field_validator("taxes", mode="before")
    @classmethod
    def _clean_taxes(cls, value):
        return s.named_taxes(value)

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Converted invoices are dated today, so the card carries no books date."""
        return True


CONTRACT = WriteContract(
    "convert_estimate", "sales", "write",
    "Convert an accepted quote to an invoice.",
    ConvertEstimate, preview=preview_convert, commit=commit_convert,
    find_by_operation_key=convert_by_key, read_set=read_set_convert,
    amounts=("total", "tax_note"), moves_money=True, policy_class="routine",
    no_date_reason={"en": "Converted invoices are dated today."})
