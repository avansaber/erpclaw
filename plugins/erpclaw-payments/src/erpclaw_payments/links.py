"""Pay links: make one by a card, list them, and fill an invoice's pay link slot.

Making a link moves no money. The preview writes nothing and calls out to no
one. The commit inserts one row with its idempotency key, then calls the
provider once; the link's id and URL come from the provider's answer only.

A paid link whose payment's posting the owner undid stays paid (`posting_undone`):
the list says so with the owner's ways on, and the invoice takes no new link
until one of them is taken.
"""
from __future__ import annotations

import hashlib
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.db import metadata
from erpclaw_core.declarations import ToolPlace
from erpclaw_core.manifest import SlotDecl
from erpclaw_core.money import canonical, fmt, to_decimal
from erpclaw_core.plugins import call_service

from . import old_links
from . import posting_undone as undone
from . import providers
from . import tables as t

TERMS = ("One payment, by card only. The link switches off when the invoice is cancelled, credited or paid "
         "another way.")
LIVE = ("unknown", "made")
SHOWS_URL = ("made", "paid")


class MakePayLink(Input):
    invoice: str = Field(min_length=1, max_length=40, description="The invoice number, as the owner said it.")
    provider: Literal["stripe", "paypal"] = Field(description="Who makes the link: stripe or paypal.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Making a link posts nothing, so it takes no date."""
        return True


class ListPayLinks(Input):
    invoice: str | None = Field(default=None, max_length=40,
                                description="An invoice number to list the links of; leave it out for every link.")


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def issued_number(said: str) -> str:
    """An invoice number as the person says it, in the engine's fixed issued form (trimmed, upper case), so the
    stored number is found by plain equality."""
    return said.strip().upper()


def _open_invoice(ctx: Ctx, said: str) -> dict | None:
    """The open invoice with this number as of the books' today, or None."""
    out = call_service(ctx, "payments", "sales.open_invoices", {"as_of": ctx.today.isoformat()})
    want = issued_number(said)
    return next((dict(inv) for inv in out["invoices"] if inv["invoice"] == want), None)


def _links_of(ctx: Ctx, number: str, states: tuple[str, ...] | None = None) -> list[dict]:
    """The invoice's links in the order made, of the given states or all."""
    q = select(t.link).where(t.link.c.company_id == ctx.company_id, t.link.c.invoice_number == number)
    if states is not None:
        q = q.where(t.link.c.state.in_(states))
    return [dict(r) for r in ctx.conn.execute(q.order_by(t.link.c.created_at, t.link.c.id)).mappings()]


def _exists(number: str, provider: str) -> Refusal:
    return Refusal(f"{number} has a {providers.title(provider)} pay link already; check payments to confirm it.",
                   "pay_link_exists")


def _plan(ctx: Ctx, inp: MakePayLink) -> dict:
    """The open invoice the link is for, or the refusal: an amount the provider cannot take is refused here, before
    anything is sent."""
    said = inp.invoice.strip()
    found = _open_invoice(ctx, said)
    if found is None:
        raise Refusal(f"{said} is not open, so it takes no pay link.", "invoice_not_open")
    live = _links_of(ctx, found["invoice"], LIVE)
    if live:
        raise _exists(found["invoice"], live[0]["provider"])
    for paid in undone.waiting(ctx, found["invoice"]):
        raise Refusal(undone.words(paid), "pay_link_paid_undone")
    if not providers.available(inp.provider):
        text = f"{providers.title(inp.provider)} pay links are not available here"
        others = [providers.title(name) for name in providers.PROVIDERS
                  if name != inp.provider and providers.available(name)]
        if others:
            text += f"; make the link with {' or '.join(others)} instead"
        raise Refusal(f"{text}.", "provider_unavailable")
    check_amount = getattr(providers.links_module(inp.provider), "check_amount", None)
    if check_amount is not None:
        check_amount(to_decimal(found["outstanding"]), found["currency"])
    return found


def _amount_text(ctx: Ctx, sh: Shown, inv: dict) -> str:
    """The open amount in the invoice's currency; a figure of the card when that is the books' currency."""
    amount, currency = to_decimal(inv["outstanding"]), inv["currency"]
    shown = sh.amount(amount) if currency == ctx.currency else fmt(amount, currency)
    return f"{shown} {currency}"


def preview_make_pay_link(ctx: Ctx, inp: MakePayLink) -> Preview:
    inv = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Make a pay link")
    sh.line("Invoice", f"{inv['invoice']} for {inv['customer']}, {_amount_text(ctx, sh, inv)} open")
    sh.line("Amount", _amount_text(ctx, sh, inv))
    sh.line("Provider", providers.title(inp.provider))
    sh.line("Terms", TERMS)
    words = getattr(providers.links_module(inp.provider), "CARD_WORDS", None)
    if words:
        sh.line("Note", str(words))
    return Preview(sh.card(), _token(inv["invoice"], inv["customer_id"], inv["outstanding"], inv["currency"],
                                     inp.provider))


def read_set_make_pay_link(ctx: Ctx, inp: MakePayLink) -> list[tuple[str, str]]:
    """The company and the invoice's links: a link made or changed since the card makes it stale."""
    found = _open_invoice(ctx, inp.invoice)
    links = _links_of(ctx, found["invoice"]) if found is not None else []
    return [("company", ctx.company_id)] + [("pay_link", row["id"]) for row in links]


def _data(provider: str, number: str, state: str, url: str) -> dict:
    return {"provider": provider, "invoice": number, "state": state, "url": url}


def commit_make_pay_link(ctx: Ctx, inp: MakePayLink, key: str) -> Result:
    inv = _plan(ctx, inp)
    number, currency, value = inv["invoice"], inv["currency"], to_decimal(inv["outstanding"])
    amount = canonical(value, currency)
    said = f"a {providers.title(inp.provider)} pay link for {number} for {fmt(value, currency)} {currency}"
    row = {"id": new_id(), "company_id": ctx.company_id, "provider": inp.provider, "invoice_number": number,
           "customer_id": inv["customer_id"], "currency": currency, "amount": amount,
           "idempotency_key": f"erpclaw-{key}", "provider_link_id": None, "url": None, "state": "unknown",
           "off_confirmed": None, "created_at": now(), "changed_at": now()}
    ctx.conn.execute(t.link.insert().values(**row))
    try:
        made = providers.links_module(inp.provider).create(ctx, dict(row))
    except Refusal as exc:
        if exc.code != "outside_no_answer":
            raise
        audit(ctx, "make_pay_link", "pay_link", row["id"], detail={"invoice": number, "state": "unknown"})
        return Result(f"Asked for {said}, but the answer was lost; the next check of payments settles it.",
                      _data(inp.provider, number, "unknown", ""))
    link_id = made.get("provider_link_id") or None
    if made.get("made") is True:
        t.set_link(ctx.conn, row["id"], link_id, made["url"], "made", None, now())
        audit(ctx, "make_pay_link", "pay_link", row["id"], detail={"invoice": number, "state": "made"})
        return Result(f"Made {said}: {made['url']}", _data(inp.provider, number, "made", made["url"]))
    if link_id is not None:
        t.set_link(ctx.conn, row["id"], link_id, None, "unknown", None, now())
    audit(ctx, "make_pay_link", "pay_link", row["id"], detail={"invoice": number, "state": "unknown"})
    return Result(f"Asked for {said}; it is not confirmed yet, and the next check of payments settles it.",
                  _data(inp.provider, number, "unknown", ""))


def pay_link_by_key(ctx: Ctx, key: str) -> Result | None:
    """The committed card's link, found by its idempotency key."""
    row = ctx.conn.execute(select(t.link).where(
        t.link.c.company_id == ctx.company_id, t.link.c.idempotency_key == f"erpclaw-{key}")).mappings().first()
    if row is None:
        return None
    url = (row["url"] or "") if row["state"] in SHOWS_URL else ""
    return Result(f"The {providers.title(row['provider'])} pay link for {row['invoice_number']} is {row['state']}.",
                  _data(row["provider"], row["invoice_number"], row["state"], url))


MAKE_PAY_LINK = WriteContract(
    "make_pay_link", "payments", "write",
    "Make a card pay link for one payment of an open invoice, through Stripe or PayPal.",
    MakePayLink, preview=preview_make_pay_link, commit=commit_make_pay_link,
    find_by_operation_key=pay_link_by_key, read_set=read_set_make_pay_link,
    moves_money=False, no_date_reason={"en": "Making a pay link posts nothing."}, amounts=())


def run_list_pay_links(ctx: Ctx, inp: ListPayLinks) -> Result:
    q = select(t.link).where(t.link.c.company_id == ctx.company_id)
    if inp.invoice and inp.invoice.strip():
        q = q.where(t.link.c.invoice_number == issued_number(inp.invoice))
    rows = ctx.conn.execute(q.order_by(t.link.c.created_at, t.link.c.id)).mappings().all()
    if not rows:
        return Result("Pay links: none.", {"links": []})
    wrong = {link["id"]: link["words"] for link in old_links.waiting(ctx)}
    links, lines, amounts = [], [f"Pay links: {len(rows)}."], []
    for row in rows:
        paid = undone.of_link(ctx, dict(row))
        url = (row["url"] or "") if row["state"] in SHOWS_URL and paid is None else ""
        entry = {"provider": row["provider"], "invoice": row["invoice_number"], "state": row["state"],
                 "amount": row["amount"], "currency": row["currency"], "url": url}
        sh = Shown(row["currency"])
        shown = sh.amount(row["amount"], "value", row["invoice_number"])
        amounts.extend(sh.amounts)
        title = providers.title(row["provider"])
        if paid is not None:
            # Paid at the provider, its posting undone: no URL, so nothing invites a second payment.
            entry.update(undone_on=paid.on.isoformat(), words=undone.words(paid))
            line = f"  {row['invoice_number']} {title} {shown} {row['currency']}, {undone.state_words(paid)}."
            lines.append(f"{line} {undone.ways(paid)}" if paid.state == undone.OPEN else line)
        else:
            lines.append(f"  {row['invoice_number']} {title} {row['state']} {shown} "
                         f"{row['currency']}" + (f" {url}" if url else ""))
            if row["id"] in wrong:  # made before the currency fix: it asks Stripe for the wrong amount
                entry["words"] = wrong[row["id"]]
                lines.append(f"    {wrong[row['id']]}")
        links.append(entry)
    return Result("\n".join(lines), {"links": links}, [], amounts)


LIST_PAY_LINKS = Contract(
    "list_pay_links", "payments", "read",
    "List the pay links, in the order made, with their provider, invoice, state, amount and URL.",
    ListPayLinks, run=run_list_pay_links, amounts=("value",))


def _invoice_number(ctx: Ctx, invoice_id: str) -> str | None:
    """The invoice's number, read from the sales invoice table. The slot is asked inside other plugins' cards
    and services (the invoice mail, the invoice document), where a service call made here would not be the
    caller's own and core refuses it."""
    invoices = metadata.tables["sales_invoice"]
    return ctx.conn.execute(select(invoices.c.number).where(
        invoices.c.company_id == ctx.company_id, invoices.c.id == invoice_id)).scalar_one_or_none()


def payment_link_fn(ctx: Ctx, invoice_id: str) -> dict | None:
    """The invoice's confirmed link (state made) as {"provider", "url", "state"}, else None."""
    number = _invoice_number(ctx, invoice_id)
    made = _links_of(ctx, number, ("made",)) if number is not None else []
    if not made:
        return None
    return {"provider": made[-1]["provider"], "url": made[-1]["url"], "state": "made"}


CONTRACTS = [MAKE_PAY_LINK, LIST_PAY_LINKS]
SLOT_FILLERS = [("payment_link", payment_link_fn)]
DECLARES = {
    "tool_areas": {"make_pay_link": ToolPlace(area="payments", place=20),
                   "list_pay_links": ToolPlace(area="payments", place=60)},
    "uses": ["sales.open_invoices"],
    "slots": {"payment_link": SlotDecl(cardinality="one", selection="the invoice's confirmed card pay link")},
}
