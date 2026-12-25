"""Sales quotes business rules. Called by the contracts and the services.

A quote never posts: it is priced at the items' list rates, dated today, and
stored with its validity. Changing it rewrites its own rows under the card's
read-set lock, so the number stays while the content moves.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Service, ServiceModel
from erpclaw_core.money import quantize, to_decimal
from erpclaw_core.numbering import next_number
from erpclaw_core.plugins import call_service

from . import tables as t

DEFAULT_VALID_DAYS = 30
EXPIRED_TEXT = "Validity period of this quote has ended."


@dataclass
class PricedLine:
    item: dict
    quantity: Decimal
    rate: Decimal
    amount: Decimal
    price_list: str | None = None  # the customer's list that priced the line, else None


def listed_flag(price_list: str | None) -> str:
    """What a quote line keeps of where its rate came from: "yes" when the customer's price list gave it, "no" when
    it was said or is the item's own. The invoice of the quote reads it to choose the tax."""
    return "no" if price_list is None else "yes"


def list_prices(ctx: Ctx, customer_id: str, items: list[dict]) -> tuple[dict[str, tuple[Decimal, str | None]],
                                                                       list[tuple[str, str]]]:
    """What the customer pays for each item: its rate and the list that gives it, with the price rows a card
    that uses them must read. Asked of the sales app, the one place that knows the lists; without the sales app
    a quote takes the item's rate and names no list."""
    try:
        got = call_service(ctx, "sales_quotes", "sales.list_prices",
                           {"customer_id": customer_id, "item_ids": [item["id"] for item in items]})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return {item["id"]: (to_decimal(item["standard_rate"]), None) for item in items}, []
    return ({row["item_id"]: (to_decimal(row["rate"]), row["price_list"]) for row in got["rows"]},
            [tuple(row) for row in got["read_rows"]])


def tax_words(ctx: Ctx, customer_id: str, lines: list[dict]) -> tuple[list[str], list[tuple[str, str]]]:
    """Where the tax of the invoice of these lines would come, in words (each line `{"item_id", "rate", "listed"}`),
    with the rows that card depends on. Asked of the sales app, the one place that knows the tax of an item; without
    the sales app a quote says nothing of tax."""
    try:
        got = call_service(ctx, "sales_quotes", "sales.tax_words", {"customer_id": customer_id, "lines": lines})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled":
            raise
        return [], []
    return list(got["words"]), [tuple(row) for row in got["read_rows"]]


def priced_words(ctx: Ctx, customer_id: str, priced: list[PricedLine]) -> tuple[list[str], list[tuple[str, str]]]:
    """The words for lines just priced: each rate with whether the customer's list gave it."""
    return tax_words(ctx, customer_id, [{"item_id": p.item["id"], "rate": format(p.rate, "f"),
                                         "listed": listed_flag(p.price_list)} for p in priced])


def stored_words(ctx: Ctx, customer_id: str, stored: list[dict]) -> tuple[list[str], list[tuple[str, str]]]:
    """The words for the lines a quote stores, each with the mark it kept (an old line has none)."""
    return tax_words(ctx, customer_id, [{"item_id": ln["item_id"], "rate": format(ln["rate"], "f"),
                                         "listed": ln["listed"]} for ln in stored])


def price_lines(ctx: Ctx, lines: list[tuple[dict, Decimal]],
                rates: list[Decimal | None] | None = None,
                customer_id: str | None = None) -> tuple[list[PricedLine], Decimal]:
    """Each line at the rate the owner stated, else at the customer's price list rate, else at the item's rate,
    rounded to the books currency (the rule of every sales document); the total is the sum."""
    listed = list_prices(ctx, customer_id, [item for item, _ in lines])[0] if customer_id is not None else {}
    out = []
    for n, (item, qty) in enumerate(lines):
        q = to_decimal(qty)
        if q <= 0:
            raise Refusal(f"The quantity for {item['name']} must be more than zero.", "bad_quantity")
        if rates is not None and rates[n] is not None:
            rate, by = to_decimal(rates[n]), None
        elif item["id"] in listed:
            rate, by = listed[item["id"]]
        else:
            rate, by = to_decimal(item["standard_rate"]), None
        out.append(PricedLine(item, q, rate, quantize(q * rate, ctx.currency), by))
    return out, sum((x.amount for x in out), Decimal("0"))


def resolve_validity(today: date, quote_date: date, valid_days: int | None, valid_till,
                     keep: date) -> date:
    """The quote's last valid date: what was said wins, else what is kept (a change keeps, a new quote
    takes the default). Saying both is refused, as is a date before the quote date."""
    if valid_days is not None and valid_till is not None:
        raise Refusal("Give either valid_days or valid_till, not both.", "valid_both")
    if valid_till is not None:
        till = valid_till
    elif valid_days is not None:
        till = today + timedelta(days=valid_days)
    else:
        till = keep
    if till < quote_date:
        raise Refusal("Valid till date cannot be before the quote date.", "valid_till_before_date")
    return till


CHOICES_AT_MOST = 10


def _newest(rows: list[dict]) -> list[str]:
    """The quotes' numbers as choices: newest by date first, at most 10 (the rule of purchases' find_bill)."""
    return [r["number"] for r in sorted(rows, key=lambda r: (r["posting_date"], r["number"]),
                                        reverse=True)[:CHOICES_AT_MOST]]


def find_estimate(ctx: Ctx, said: str) -> dict:
    """The company's quote by its number (as the owner said it) or its number tail, never by its internal
    row id (rule 3: the model never supplies an id). A tail fitting two or more quotes comes back with those
    as choices (estimate_ambiguous), a number fitting nothing with the newest quotes (estimate_unknown;
    rule 8): newest first, at most 10."""
    rows = [dict(r) for r in ctx.conn.execute(select(t.estimate).where(
        t.estimate.c.company_id == ctx.company_id)).mappings()]
    want = said.strip().upper()
    for r in rows:
        if r["number"].upper() == want:
            return r
    stripped = said.strip()
    if stripped.isdigit():
        suffix = f"-{int(stripped):05d}"
        tail = [r for r in rows if r["number"].endswith(suffix)]
        if len(tail) == 1:
            return tail[0]
        if len(tail) > 1:
            numbers = _newest(tail)
            raise Refusal(f"More than one estimate ends in {said}: {', '.join(numbers)}. Which one?",
                          "estimate_ambiguous", options=numbers, field="estimate",
                          choices=[{"label": n, "ref": {"estimate": n}} for n in numbers])
    numbers = _newest(rows)
    raise Refusal(f"I can't find estimate '{said}'. Ask me to list estimates to see their numbers.",
                  "estimate_unknown", options=numbers, field="estimate",
                  choices=[{"label": n, "ref": {"estimate": n}} for n in numbers])


def find_estimate_by_id(ctx: Ctx, estimate_id: str) -> dict | None:
    """The company's quote with this internal row id, for code that already holds one (the conversion's
    `mark_ordered`): never for the owner's words. None when no quote has it."""
    row = ctx.conn.execute(select(t.estimate).where(
        t.estimate.c.company_id == ctx.company_id, t.estimate.c.id == estimate_id)).mappings().first()
    return dict(row) if row is not None else None


def estimate_lines(ctx: Ctx, estimate_id: str) -> list[dict]:
    """A quote's lines in their order on it."""
    return [dict(r) for r in ctx.conn.execute(select(t.estimate_line).where(
        t.estimate_line.c.company_id == ctx.company_id, t.estimate_line.c.estimate_id == estimate_id
    ).order_by(t.estimate_line.c.line_no)).mappings()]


def invoice_number(ctx: Ctx, stored: str | None) -> str | None:
    """The stored invoice link as its number, for owner-facing words. The link is kept exactly as the
    caller gave it (an id or a number); an id resolves through the sales read, an exact issued number
    next and then the same number upper-cased, as the legacy lookup did. A miss, or the sales app off,
    keeps the stored text."""
    if not stored:
        return stored
    for inp in ({"invoice_id": stored}, {"number": stored}, {"number": stored.strip().upper()}):
        try:
            return call_service(ctx, "sales_quotes", "sales.invoice_state", inp)["number"]
        except Refusal as exc:
            if exc.code == "plugin_not_enabled":
                return stored
            if exc.code != "invoice_unknown":
                raise
    return stored


def check_open(ctx: Ctx, est: dict) -> None:
    """A quote takes a change only while stored open and still valid."""
    if est["status"] == "ordered":
        raise Refusal(f"Already converted to {invoice_number(ctx, est['converted_invoice_id'])}.",
                      "estimate_ordered")
    if est["status"] != "open":
        raise Refusal(f"{est['number']} is lost, so it can't be changed.", "estimate_not_open")
    if est["valid_till"] < ctx.today:
        raise Refusal(f"{est['number']} expired on {est['valid_till']:%d %b %Y}, so it can't be changed.",
                      "estimate_expired")


def create_estimate(ctx: Ctx, customer: dict, priced: list[PricedLine], total: Decimal, posting_date: date,
                    valid_till: date, operation_key: str) -> dict:
    """Store the quote as open with its lines, numbered from the EST series."""
    number = next_number(ctx, "EST", posting_date)
    est_id = new_id()
    ctx.conn.execute(t.estimate.insert().values(
        id=est_id, company_id=ctx.company_id, number=number, customer_id=customer["id"],
        posting_date=posting_date, valid_till=valid_till, currency=ctx.currency, total=total, status="open",
        operation_key=operation_key, created_at=now()))
    for n, p in enumerate(priced):
        ctx.conn.execute(t.estimate_line.insert().values(
            id=new_id(), company_id=ctx.company_id, estimate_id=est_id, currency=ctx.currency, line_no=n + 1,
            item_id=p.item["id"], quantity=p.quantity, rate=p.rate, amount=p.amount,
            listed=listed_flag(p.price_list)))
    audit(ctx, "create_estimate", "sales_estimate", est_id, detail={"number": number, "total": str(total)})
    return {"id": est_id, "number": number, "total": total}


def apply_change(ctx: Ctx, est: dict, *, total: Decimal, valid_till: date, status: str, operation_key: str,
                 priced: list[PricedLine] | None) -> None:
    """Rewrite the open quote's own rows: total, validity, status and key, and, for new lines, the lines
    themselves (replaced, never edited). Refused if the row changed underneath."""
    res = ctx.conn.execute(t.estimate.update().where(
        t.estimate.c.id == est["id"], t.estimate.c.status == "open").values(
        total=total, valid_till=valid_till, status=status, operation_key=operation_key))
    if res.rowcount != 1:
        raise Refusal(f"{est['number']} changed while it was being saved; nothing was saved.", "conflict")
    if priced is not None:
        ctx.conn.execute(t.estimate_line.delete().where(t.estimate_line.c.company_id == ctx.company_id,
                                                        t.estimate_line.c.estimate_id == est["id"]))
        for n, p in enumerate(priced):
            ctx.conn.execute(t.estimate_line.insert().values(
                id=new_id(), company_id=ctx.company_id, estimate_id=est["id"], currency=ctx.currency,
                line_no=n + 1, item_id=p.item["id"], quantity=p.quantity, rate=p.rate, amount=p.amount,
                listed=listed_flag(p.price_list)))
    audit(ctx, "change_estimate", "sales_estimate", est["id"],
          detail={"number": est["number"], "total": str(total), "status": status})


def customer_name(ctx: Ctx, customer_id: str) -> str:
    from erpclaw_core import models as m

    return ctx.conn.execute(select(m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == customer_id)).scalar_one()


def item_names(ctx: Ctx, item_ids: list[str]) -> dict[str, str]:
    """The items' names by id, in one read."""
    from erpclaw_core import models as m

    if not item_ids:
        return {}
    return dict(ctx.conn.execute(select(m.item.c.id, m.item.c.name).where(
        m.item.c.company_id == ctx.company_id, m.item.c.id.in_(sorted(set(item_ids))))).all())


def get_estimate_data(ctx: Ctx, est: dict) -> dict:
    """The quote plus its lines as plain data: every figure canonical text, dates ISO."""
    lines = estimate_lines(ctx, est["id"])
    names = item_names(ctx, [ln["item_id"] for ln in lines])
    return {
        "id": est["id"], "number": est["number"], "customer_id": est["customer_id"],
        "customer": customer_name(ctx, est["customer_id"]),
        "posting_date": est["posting_date"].isoformat(), "valid_till": est["valid_till"].isoformat(),
        "currency": est["currency"], "total": str(est["total"]), "status": est["status"],
        "converted_invoice_id": est["converted_invoice_id"],
        "lines": [{
            "id": ln["id"], "line_no": ln["line_no"], "item_id": ln["item_id"],
            "item": names[ln["item_id"]], "quantity": format(ln["quantity"], "f"),
            "rate": format(ln["rate"], "f"), "amount": str(ln["amount"]), "listed": ln["listed"],
        } for ln in lines],
    }


def mark_ordered_flip(ctx: Ctx, est: dict, invoice_id: str) -> dict:
    """Flip the open quote to ordered and link the invoice, kept exactly as given. Refused if the row
    changed underneath, naming what it became."""
    res = ctx.conn.execute(t.estimate.update().where(
        t.estimate.c.id == est["id"], t.estimate.c.status == "open").values(
        status="ordered", converted_invoice_id=invoice_id))
    if res.rowcount != 1:
        fresh = ctx.conn.execute(select(t.estimate).where(t.estimate.c.id == est["id"])).mappings().first()
        if fresh is not None and fresh["status"] == "ordered":
            raise Refusal(f"Already converted to {invoice_number(ctx, fresh['converted_invoice_id'])}.",
                          "estimate_ordered")
        if fresh is not None and fresh["status"] != "open":
            raise Refusal(f"{est['number']} is lost, so it can't be ordered.", "estimate_not_open")
        raise Refusal(f"{est['number']} changed while it was being saved; nothing was saved.", "conflict")
    # the record of this conversion, in the same transaction: it outlives the link a cancel clears
    ctx.conn.execute(t.conversion.insert().values(id=new_id(), company_id=ctx.company_id, estimate_id=est["id"],
                                                  invoice_id=invoice_id, converted_at=now()))
    audit(ctx, "mark_ordered", "sales_estimate", est["id"],
          detail={"number": est["number"], "invoice": invoice_id})
    return {**est, "status": "ordered", "converted_invoice_id": invoice_id}


# ---------- the cancel of a converted invoice gives its quote back ----------

def _linked(ctx: Ctx, invoice_id: str, invoice_number: str) -> list[dict]:
    """The ordered quotes whose link names this invoice, by its id or its number (a link is kept exactly as
    the converter gave it)."""
    return [dict(r) for r in ctx.conn.execute(select(t.estimate).where(
        t.estimate.c.company_id == ctx.company_id, t.estimate.c.status == "ordered",
        t.estimate.c.converted_invoice_id.in_([invoice_id, invoice_number])).order_by(
        t.estimate.c.number)).mappings()]


def converted_from(ctx: Ctx, invoice_id: str, invoice_number: str) -> dict | None:
    """The quote an invoice was converted from. First the record of its conversion (`sales_estimate_conversion`,
    one row per conversion, never changed or deleted), which outlives the link that a cancel of the invoice
    clears; else the quote that links it now (a link set outside a conversion has no record). Never the audit
    log."""
    c, e = t.conversion, t.estimate
    recorded = ctx.conn.execute(select(e).join(c, (c.c.company_id == e.c.company_id) & (c.c.estimate_id == e.c.id))
                                .where(c.c.company_id == ctx.company_id,
                                       c.c.invoice_id.in_([invoice_id, invoice_number]))
                                .order_by(c.c.converted_at.desc().nulls_last(), e.c.number)).mappings().first()
    if recorded is not None:
        return dict(recorded)
    linked = _linked(ctx, invoice_id, invoice_number)
    return linked[0] if linked else None


def reopen_for_cancel(ctx: Ctx, invoice_id: str, invoice_number: str) -> list[str]:
    """Give back each quote linked to this invoice, which the caller cancels in this same transaction: ordered
    to open with the link cleared, nothing else changed. The database allows this one backward move only
    while the linked invoice stands cancelled in the current transaction (sq_0002). The record of the
    conversion stays as it is; the audit log records the move (the event): the quote, the cancelled invoice,
    the time."""
    numbers = []
    for est in _linked(ctx, invoice_id, invoice_number):
        res = ctx.conn.execute(t.estimate.update().where(
            t.estimate.c.id == est["id"], t.estimate.c.status == "ordered",
            t.estimate.c.converted_invoice_id == est["converted_invoice_id"]).values(
            status="open", converted_invoice_id=None))
        if res.rowcount != 1:
            raise Refusal(f"{est['number']} changed while it was being saved; nothing was saved.", "conflict")
        audit(ctx, "reopen_estimate", "sales_estimate", est["id"],
              detail={"number": est["number"], "invoice": est["converted_invoice_id"],
                      "invoice_number": invoice_number})
        numbers.append(est["number"])
    return numbers


class InvoiceIn(ServiceModel):
    invoice_id: str = Field(min_length=1, max_length=36, description="The invoice's id.")
    invoice_number: str = Field(min_length=1, max_length=30, description="The invoice's number.")


class InvoiceEstimateOut(ServiceModel):
    number: str | None  # the quote the invoice was converted from, if any
    ordered: bool  # that quote stands ordered with this invoice linked


class ReopenEstimateOut(ServiceModel):
    numbers: list[str]  # the quotes given back


def invoice_estimate(ctx: Ctx, inp: InvoiceIn) -> dict:
    """The quote an invoice was converted from (by the record of the conversion first), and whether it still
    stands ordered with this invoice linked. A read: the cancel asks it before it gives a quote back, the
    conversion's read-back for the quote number."""
    est = converted_from(ctx, inp.invoice_id, inp.invoice_number)
    if est is None:
        return {"number": None, "ordered": False}
    return {"number": est["number"], "ordered": est["status"] == "ordered"
            and est["converted_invoice_id"] in (inp.invoice_id, inp.invoice_number)}


def reopen_estimate(ctx: Ctx, inp: InvoiceIn) -> dict:
    """The cancel of an invoice gives its quote back. A write service: it runs only in the caller's commit,
    and only the sales plugin's cancel_invoice uses it; no tool reopens a quote."""
    return {"numbers": reopen_for_cancel(ctx, inp.invoice_id, inp.invoice_number)}


INVOICE_ESTIMATE = Service("invoice_estimate", "read", InvoiceIn, InvoiceEstimateOut, invoice_estimate)
REOPEN_ESTIMATE = Service("reopen_estimate", "write", InvoiceIn, ReopenEstimateOut, reopen_estimate)
CANCEL_SERVICES = [INVOICE_ESTIMATE, REOPEN_ESTIMATE]
