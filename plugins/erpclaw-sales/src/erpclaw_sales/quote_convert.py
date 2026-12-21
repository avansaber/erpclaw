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
discount, no custom rate and no line taxes (quotes carry none of these).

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

from pydantic import Field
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

from . import attachments as at
from . import service as s
from . import stock_sales as ss
from . import tables as t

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
    priced, total = s.price_lines(ctx, lines, rates)
    held = sum((to_decimal(n.invoice["total"]) for n in netted), Decimal(0))
    if netted and held >= total:
        raise Refusal(f"The deposits on {quote['number']} come to {fmt(held, ctx.currency)} {ctx.currency}, "
                      f"not below the quote total of {fmt(total, ctx.currency)} {ctx.currency}.",
                      "deposits_exceed_total")
    stock = ss.StockPlan()
    if inp.submit:
        wanted = [ss.Issued(k, item, qty, ss.source(ctx, item, qty), ss.ZERO)
                  for k, (item, qty) in enumerate(lines) if ss.is_stock(item)]
        stock = ss.preview_issue(ctx, "sales_invoice", ctx.today, wanted)
    return ConvertPlan(quote, customer, items, lines, rates, priced, total, stock, netted)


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
        ss.show_card_rows(sh, i.card_rows)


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
    by_line = {i.key: i for i in plan.stock.issued}
    for k, p in enumerate(priced):
        sh.line("Item", f"{fmt_qty(p.quantity)} x {p.item['name']} @ "
                        f"{sh.unit_price(p.rate)} = {sh.amount(p.amount)}")
        if k in by_line:
            _stock_lines(sh, ss.StockPlan([by_line[k]]))
    netted_tax, netted_posting = None, []
    if plan.netted:
        netted_tax, netted_posting = s.netted_posting(ctx, cust["id"], [p.amount for p in priced], total,
                                                      [n.deduction for n in plan.netted])
        for n in plan.netted:
            text = f"{n.invoice['number']}: {sh.amount(n.deduction.amount)}"
            for item in n.deduction.taxed.taxes:
                text += f" plus {item['name']} {sh.amount(item['amount'])}"
            sh.line("Less deposit", text)
        total = netted_tax.total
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
        posting = s.invoice_posting_lines(ctx, cust["id"], total)
        ledger.check_post(ctx, ctx.today, "sales_invoice", None,
                          posting + plan.stock.lines)
        sh.book(f"Accounts Receivable ({cust['name']}) +{sh.amount(total)}")
        sh.book(f"Sales +{sh.amount(total)}")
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
                   *[(i.key, i.source.warehouse, i.cost) for i in plan.stock.issued],
                   *[(f["id"], f["file_id"], f["sha256"]) for f in follows],
                   *[_netted_token(n) for n in plan.netted])
    # the approval amount: the converted invoice's total, in the books currency
    return Preview(sh.card(), token, needs=ApprovalNeeds(amount=total),
                   policy_class=ss.card_class(unbilled))


def _unbilled_orders(ctx: Ctx, plan: ConvertPlan) -> tuple[ss.Unbilled, ...]:
    """The sales orders whose delivered goods the conversion issues again (a draft issues none)."""
    return ss.unbilled_orders(ctx, plan.customer["id"], {i.item["id"]: i.item["name"] for i in plan.stock.issued})


def _netted_token(n) -> tuple:
    """A standing deposit as the convert card read it: its invoice, its line and its tax rows."""
    d = n.deduction
    return (n.invoice["id"], n.invoice["status"], n.invoice["total"], n.line["id"], n.line["amount"],
            n.line["account_id"], *n.tax_ids,
            *[(item["tax_id"], item["base"], item["amount"]) for item in d.taxed.taxes])


def read_set_convert(ctx: Ctx, inp: ConvertEstimate) -> list[tuple[str, str]]:
    plan = _resolve_convert(ctx, inp)
    return [("company", ctx.company_id), ("party", plan.customer["id"]),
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
                      customer: str, total: Decimal, due, submitted: bool) -> Result:
    sh = Shown(ctx.currency)
    shown = _money(sh, total, "total", invoice_number)
    kind = "invoice" if submitted else "draft invoice"
    text = (f"Converted quote {estimate_number} to {kind} {invoice_number} "
            f"for {customer}: {shown}, due {due:%d %b %Y}.")
    return Result(text, {"number": invoice_number, "total": str(total)},
                  [shown], sh.amounts)


def commit_convert(ctx: Ctx, inp: ConvertEstimate, key: str) -> Result:
    plan = _resolve_convert(ctx, inp)
    if plan.netted:
        r = s.create_invoice(ctx, plan.customer, plan.lines, ctx.today, submit=inp.submit, operation_key=key,
                             rates=plan.rates, deductions=[n.deduction for n in plan.netted])
    else:
        r = s.create_invoice(ctx, plan.customer, plan.lines, ctx.today,
                             submit=inp.submit, operation_key=key, rates=plan.rates)
    follows = list(ctx.extra.get("sales_convert_files") or [])
    if follows:
        at.copy_files(ctx, person=ctx.actor, rows=follows, to_type="sales_invoice", to_id=r["id"],
                      operation_key=key)
    ordered = {"estimate_id": plan.quote["id"], "invoice_id": r["id"]}
    if plan.netted:
        ordered["deposit_held"] = True
    call_service(ctx, "sales", "sales_quotes.mark_ordered", ordered)
    return _converted_result(ctx, plan.quote["number"], r["number"],
                             plan.customer["name"], r["total"], r["due"],
                             r["submitted"])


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
                             r["total"], r["due_date"], r["status"] != "draft")


class ConvertEstimate(Input):
    estimate: str = Field(description="The quote number, e.g. EST-2026-00001.",
                          max_length=30)
    submit: bool = Field(default=True,
                         description="false only if the owner asked for a draft.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Converted invoices are dated today, so the card carries no books date."""
        return True


CONTRACT = WriteContract(
    "convert_estimate", "sales", "write",
    "Convert an accepted quote to an invoice.",
    ConvertEstimate, preview=preview_convert, commit=commit_convert,
    find_by_operation_key=convert_by_key, read_set=read_set_convert,
    amounts=("total",), moves_money=True, policy_class="routine",
    no_date_reason={"en": "Converted invoices are dated today."})
