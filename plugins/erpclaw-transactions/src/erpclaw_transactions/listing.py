"""List posted ledger lines with balances, and find one posting line.

`list_transactions` is the read: posting date, seq and line order (ERPNext's
General Ledger report orders by posting date, account, creation; ours is date,
seq, line number), an opening balance, one row per line with a running
balance, and a closing balance. `resolve_posting` and `resolve_line` are the
shared lookup the recategorize change uses too.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, replace
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result, Shown
from erpclaw_core.manifest import parse_use
from erpclaw_core.masters import customers, find_customer, find_supplier, suppliers
from erpclaw_core.money import fmt, quantize
from erpclaw_core.periods import period_for
from erpclaw_core.plugins import REGISTRY, call_service

NAME = "list_transactions"
PAGE_SIZE = 25

# A control account: what a customer owes, or what a supplier is owed. Only the
# source document changes it, never a journal and never a recategorize.
CONTROL_TYPES = ("receivable", "payable")

# A document-owned posting: its document has its own undo (reverse or cancel),
# so none of its lines is recategorized; the owner undoes the document and
# records it again. Journal lines stay movable. Sales kinds list here too;
# recategorize.py refines them to real home documents only.
PROTECTED_VOUCHER_TYPES = ("sales_payment", "sales_invoice", "supplier_payment", "tax_payment",
                            "stock_goods_received", "stock_opening", "stock_count", "stock_write_off")


class ListPeriod(Input):
    kind: str = Field(description="this_month, last_month, year or from_to.")
    year: int | None = Field(default=None, description="The financial year number, for kind year.")
    start: dt.date | None = Field(
        default=None, description="The first date covered, YYYY-MM-DD, for kind from_to.")
    end: dt.date | None = Field(
        default=None, description="The last date covered, YYYY-MM-DD, for kind from_to.")


class ListTransactions(Input):
    account: str | None = Field(
        default=None, description=(
            "The account as the owner named it: its name in the owner's words (e.g. bank, cash, rent), "
            "or its number if the owner said one. Never send the number and the name together. "
            "Leave empty only when the owner named no account."))
    period: ListPeriod | None = Field(
        default=None, description="Which dates the list covers: kind this_month, last_month, year (with year) "
                                  "or from_to (with start and end). Leave empty for the current month to today.")
    party: str | None = Field(
        default=None, description="A customer or supplier name the list is limited to.")
    page: int = Field(default=1, ge=1, le=1000000,
                      description="Page number requested by the owner; the first page is 1.")


def _party_ambiguous(said: str, names: list[str]) -> Refusal:
    return Refusal(f"More than one customer or supplier matches '{said}': {', '.join(names)}. Which one?",
                   "party_ambiguous", options=names, field="party",
                   choices=[{"label": n, "ref": n} for n in names])


def resolve_party(ctx: Ctx, said: str) -> dict:
    """The one customer or supplier `said` names, through the masters name
    match on each kind. No fit anywhere refuses `party_unknown` with every
    customer and supplier name as choices; more than one fit refuses the
    masters-shaped ambiguous question with the fits as choices."""
    rows = [*customers(ctx), *suppliers(ctx)]
    exact = [r for r in rows if r["name"] == said]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise _party_ambiguous(said, sorted({r["name"] for r in exact}))
    found: list[dict] = []
    fits: list[str] = []
    for find in (find_customer, find_supplier):
        try:
            found.append(find(ctx, said))
        except Refusal as err:
            if err.code.endswith("_ambiguous"):
                fits.extend(err.options)
    if len(found) == 1 and not fits:
        return found[0]
    names = sorted({r["name"] for r in found} | set(fits))
    if names:
        raise _party_ambiguous(said, names)
    labels = sorted(r["name"] for r in rows)
    raise Refusal(f"I can't find a customer or supplier called '{said}'.", "party_unknown",
                  options=labels, field="party", choices=[{"label": n, "ref": n} for n in labels])


CALLER = "transactions"
SERVICE = "voucher_numbers"


def _declared() -> set[str]:
    """The number lookups this plugin declared in its manifest's uses and the
    registry has: asked in registry order, never imported."""
    uses = {use for use, _ in map(parse_use, REGISTRY.plugins[CALLER].manifest.uses)}
    return {n for n in uses if n in REGISTRY.services and n != f"{CALLER}.{SERVICE}"}


def _owners() -> dict[str, str]:
    """Each voucher type's number lookup, from the registry's manifests: only a
    type its own plugin lists in voucher_types is ever asked. A journal
    posting already carries its number and lists no type, so it is never
    asked; transfer and tax_payment postings already carry their numbers too,
    but their lookups are asked and stay silent on pairs. The core's own
    types are answered beside this map, through the core's lookup."""
    out: dict[str, str] = {}
    for plugin in REGISTRY.order:
        name = f"{plugin}.{SERVICE}"
        if name not in _declared():
            continue
        for voucher_type in REGISTRY.plugins[plugin].manifest.voucher_types:
            out.setdefault(voucher_type, name)
    return out


def voucher_numbers(ctx: Ctx, pairs: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """Each asked (voucher type, id) pair's document number: the core's own
    types through the core's lookup, the rest through the owning plugin's
    lookup. A pair no lookup answers — another type, a missing row, a
    switched-off plugin — stays out, and the caller keeps its fallback."""
    out: dict[tuple[str, str], str] = {}
    if not pairs:
        return out
    from erpclaw_core import voucher_numbers as core_numbers
    core_wanted = {p for p in pairs if p[0] in core_numbers.VOUCHER_TYPES}
    if core_wanted:
        out.update(core_numbers.numbers_for_pairs(ctx, core_wanted))
    owners = _owners()
    by_service: dict[str, list[tuple[str, str]]] = {}
    for voucher_type, voucher_id in pairs:
        name = owners.get(voucher_type)
        if name is not None:
            by_service.setdefault(name, []).append((voucher_type, voucher_id))
    for name, wanted in by_service.items():
        try:
            found = call_service(ctx, CALLER, name, {"pairs": [
                {"voucher_type": t, "voucher_id": i} for t, i in sorted(wanted)]})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
            continue
        for hit in found.get("numbers", []):
            out[(hit["voucher_type"], hit["voucher_id"])] = hit["number"]
    return out


def display_voucher(ctx: Ctx, posting: dict) -> str:
    """What the owner sees for the posting: its document number through the
    registry, else the voucher id the posting carries."""
    key = (posting["voucher_type"], posting["voucher_id"])
    return voucher_numbers(ctx, {key}).get(key, posting["voucher_id"])


def _posting_of_number(ctx: Ctx, voucher: str) -> dict | None:
    """The one posting a document number names, through every declared lookup
    in registry order: the first answer that names a posting of these books.
    A switched-off plugin's numbers stay unfound."""
    declared = _declared()
    for name in [f"{p}.{SERVICE}" for p in REGISTRY.order if f"{p}.{SERVICE}" in declared]:
        try:
            found = call_service(ctx, CALLER, name, {"number": voucher})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled":
                raise
            continue
        hit = found.get("posting")
        if hit is None:
            continue
        row = ctx.conn.execute(select(m.posting).where(
            m.posting.c.company_id == ctx.company_id,
            m.posting.c.voucher_type == hit["voucher_type"],
            m.posting.c.voucher_id == hit["voucher_id"]).order_by(m.posting.c.seq)).mappings().first()
        if row is not None:
            return dict(row)
    return None


def resolve_posting(ctx: Ctx, voucher: str) -> dict:
    """The posting the owner named: all digits name its posting number, anything
    else its voucher number across voucher types — first the id the posting
    carries, then each document number through the registry and the core's
    lookup. Else `voucher_unknown`."""
    q = select(m.posting).where(m.posting.c.company_id == ctx.company_id)
    if voucher.isascii() and voucher.isdigit():
        q = q.where(m.posting.c.seq == int(voucher))
    else:
        q = q.where(m.posting.c.voucher_id == voucher)
    row = ctx.conn.execute(q.order_by(m.posting.c.seq)).mappings().first()
    if row is not None:
        return dict(row)
    if not voucher.isascii() or not voucher.isdigit():
        found = _posting_of_number(ctx, voucher)
        if found is not None:
            return found
        from erpclaw_core import voucher_numbers as core_numbers
        hit = core_numbers.posting_for_number(ctx, voucher)
        if hit is not None:
            row = ctx.conn.execute(select(m.posting).where(
                m.posting.c.company_id == ctx.company_id,
                m.posting.c.voucher_type == hit["voucher_type"],
                m.posting.c.voucher_id == hit["voucher_id"]).order_by(m.posting.c.seq)).mappings().first()
            if row is not None:
                return dict(row)
    raise Refusal(f"I can't find {voucher} in these books.", "voucher_unknown")


def posting_lines(ctx: Ctx, posting_id: str) -> list[dict]:
    return [dict(r) for r in ctx.conn.execute(select(m.ledger_entry).where(
        m.ledger_entry.c.posting_id == posting_id).order_by(m.ledger_entry.c.line_no)).mappings()]


def _line_account_types(ctx: Ctx, rows: list[dict]) -> dict[str, str | None]:
    ids = {r["account_id"] for r in rows}
    return dict(ctx.conn.execute(select(m.account.c.id, m.account.c.account_type).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id.in_(ids))).all())


def resolve_line(ctx: Ctx, posting: dict, voucher: str, line: int | None) -> tuple[dict, int]:
    """The posting's line: the numbered one, or, when no line was named, line 1
    exactly when the posting holds one movable (non-control) line. Anything
    else refuses `line_unknown` and never guesses."""
    rows = posting_lines(ctx, posting["id"])
    if line is not None:
        for r in rows:
            if r["line_no"] == line:
                return r, line
        raise Refusal(f"{voucher} has no line {line}.", "line_unknown")
    kinds = _line_account_types(ctx, rows)
    if sum(1 for r in rows if kinds.get(r["account_id"]) not in CONTROL_TYPES) == 1:
        first = next(r for r in rows if r["line_no"] == 1)
        return first, 1
    raise Refusal(f"{voucher} has no line 1.", "line_unknown")


@dataclass
class ListedLine:
    """One ledger line in books money (the functional columns), with the line's own currency and
    transaction figures for a line in another currency."""
    day: dt.date
    seq: int
    voucher: str
    voucher_type: str
    memo: str | None
    number: str
    name: str
    party: str | None
    debit: Decimal
    credit: Decimal
    currency: str
    transaction_debit: Decimal
    transaction_credit: Decimal
    foreign: bool


def query_lines(ctx: Ctx, *, account_id: str | None, party_id: str | None,
                start: dt.date, end: dt.date) -> list[ListedLine]:
    """Every matching ledger line in date, seq, line order, reading posting
    plus ledger entry joined to account and party (never a plugin table).
    Debit and credit are books money, as `ledger.balance` reads them; a foreign line keeps its own figures beside them."""
    p, e, a, party = m.posting, m.ledger_entry, m.account, m.party
    q = select(p.c.posting_date, p.c.seq, p.c.voucher_type, p.c.voucher_id, p.c.memo, a.c.number, a.c.name,
               party.c.name.label("party_name"), e.c.functional_debit, e.c.functional_credit,
               e.c.currency, e.c.functional_currency, e.c.debit, e.c.credit).select_from(
        p.join(e, e.c.posting_id == p.c.id).join(a, a.c.id == e.c.account_id)
        .outerjoin(party, party.c.id == e.c.party_id)).where(
        p.c.company_id == ctx.company_id, p.c.posting_date >= start, p.c.posting_date <= end)
    if account_id is not None:
        q = q.where(e.c.account_id == account_id)
    if party_id is not None:
        q = q.where(e.c.party_id == party_id)
    out = []
    for r in ctx.conn.execute(q.order_by(p.c.posting_date, p.c.seq, e.c.line_no)).mappings():
        out.append(ListedLine(r["posting_date"], r["seq"], r["voucher_id"], r["voucher_type"], r["memo"],
                              r["number"], r["name"], r["party_name"], r["functional_debit"],
                              r["functional_credit"], r["currency"], r["debit"], r["credit"],
                              r["currency"] != r["functional_currency"]))
    return out


def opening_balance(ctx: Ctx, account_id: str | None, party_id: str | None, start: dt.date) -> Decimal:
    """Debit minus credit before the first date, in books money; 0.00 when no account is named."""
    if account_id is None:
        return Decimal("0.00")
    if party_id is None:
        return ledger.balance(ctx, account_id, start - dt.timedelta(days=1))
    le, p = m.ledger_entry, m.posting
    rows = ctx.conn.execute(select(le.c.functional_debit, le.c.functional_credit).join(
        p, p.c.id == le.c.posting_id).where(
        le.c.company_id == ctx.company_id, le.c.account_id == account_id,
        le.c.party_id == party_id, p.c.posting_date < start)).all()
    return sum((r.functional_debit - r.functional_credit for r in rows), Decimal("0"))


def _exact(value: Decimal, currency: str) -> str:
    return format(quantize(value, currency), "f")


def _row(ln: ListedLine, balance: Decimal, books: str) -> dict:
    """One line's data: debit, credit and balance in books money; a foreign line adds its own currency and
    figures, named as the transaction's, each at its own currency's scale."""
    row = {"date": ln.day.isoformat(), "seq": ln.seq, "voucher": ln.voucher, "memo": ln.memo,
           "debit": _exact(ln.debit, books), "credit": _exact(ln.credit, books),
           "party": ln.party, "balance": _exact(balance, books)}
    if ln.foreign:
        row.update({"transaction_currency": ln.currency,
                    "transaction_debit": _exact(ln.transaction_debit, ln.currency),
                    "transaction_credit": _exact(ln.transaction_credit, ln.currency)})
    return row


def run_list(ctx: Ctx, inp: ListTransactions) -> Result:
    fy_start = ctx.conn.execute(select(m.company.c.fiscal_year_start_month).where(
        m.company.c.id == ctx.company_id)).scalar_one()
    if inp.period is None:
        period = period_for("this_month", ctx.today, fy_start)
    else:
        period = period_for(inp.period.kind, ctx.today, fy_start, year=inp.period.year,
                            start=inp.period.start, end=inp.period.end)
    account = find_account(ctx, inp.account) if inp.account is not None else None
    party = resolve_party(ctx, inp.party) if inp.party is not None else None
    every = query_lines(ctx, account_id=account["id"] if account else None,
                        party_id=party["id"] if party else None, start=period.start, end=period.end)
    opening = opening_balance(ctx, account["id"] if account else None,
                              party["id"] if party else None, period.start)
    running, balances = opening, []
    for ln in every:
        running += ln.debit - ln.credit
        balances.append(running)
    closing = running
    sh = Shown(ctx.currency)
    opening_shown = sh.amount(opening, "value", "opening")
    closing_shown = sh.amount(closing, "value", "closing")
    label = f"{account['number']} {account['name']}" if account else "All accounts"
    if party is not None:
        label += f" for {party['name']}"
    text = f"{label}, {period.start:%d %b %Y} to {period.end:%d %b %Y}. Opening {opening_shown}."
    page_rows = every[(inp.page - 1) * PAGE_SIZE:inp.page * PAGE_SIZE]
    if page_rows:
        # What the owner sees per line: the document's number through the
        # registry, else the voucher id the posting carries.
        labels = voucher_numbers(ctx, {(ln.voucher_type, ln.voucher) for ln in page_rows})
        page_rows = [replace(ln, voucher=labels.get((ln.voucher_type, ln.voucher), ln.voucher))
                     for ln in page_rows]
    if not page_rows:
        text += f" No lines on page {inp.page}."
    for ln, bal in zip(page_rows, balances[(inp.page - 1) * PAGE_SIZE:inp.page * PAGE_SIZE]):
        side = ("in", ln.debit, ln.transaction_debit) if ln.debit > 0 else ("out", ln.credit, ln.transaction_credit)
        where = "" if account else f" {ln.number} {ln.name}"
        own = f" ({fmt(side[2], ln.currency)} {ln.currency})" if ln.foreign else ""
        text += (f" {ln.day.day} {ln.day:%b} {ln.voucher}{where} {side[0]} {fmt(side[1], ctx.currency)}{own}, "
                 f"balance {fmt(bal, ctx.currency)}.")
    text += f" Closing {closing_shown}."
    rows = [_row(ln, bal, ctx.currency)
            for ln, bal in zip(page_rows, balances[(inp.page - 1) * PAGE_SIZE:inp.page * PAGE_SIZE])]
    data = {"rows": rows, "opening": _exact(opening, ctx.currency),
            "closing": _exact(closing, ctx.currency), "count": len(every), "page": inp.page}
    return Result(text, data, [opening_shown, closing_shown], sh.amounts)


CONTRACT = Contract(NAME, "transactions", "read",
                    "List posted ledger lines with opening, running and closing balances.",
                    ListTransactions, run=run_list, amounts=("value", "row"))
