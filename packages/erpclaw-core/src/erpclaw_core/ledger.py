"""The posting service: the only writer of `posting` and `ledger_entry`.

`post` checks, in order, stopping at the first failure (nothing is written):
  1. the company exists (its chain head is locked first)
  2. the posting date falls in an open fiscal period of the company (locked next);
     only the year-end close posts into a locked period, through a private path
  3. at least two lines
  4. every account is this company's, not a group, not frozen; a receivable
     line names a customer and a payable line a supplier of this company;
     other lines name no party
  5. every amount parses at its line currency's scale, is not negative,
     and exactly one side of each line is positive; a foreign line's rate is
     positive with at most 8 decimals and its books amounts equal the
     converted transaction amounts
  6. debits equal credits exactly on the books amounts (a rounding residue is a line of its own,
     added by `balance_with_rounding` for a home posting or by the caller as an
     exchange line for a foreign one, never absorbed here)
  7. the voucher is new for the company
  8. opening entries: balance sheet accounts only, in the first fiscal year, and
     never dated after an ordinary posting; an ordinary posting is never dated
     before an opening entry (both checked under the chain-head lock). Opening
     stock and its undo are not ordinary postings here: old books may hold
     stock dated before the day the books start, and still take their balances

Locks, always in this order, held to commit: the company's chain head, then
the period. They are row locks (SELECT ... FOR UPDATE).

Rows are never updated or deleted (database triggers refuse it): a reversal is
a mirror posting linked to its original. Each posting extends the company's
hash chain; `verify_chain` recomputes it.

A ledger line carries its transaction amount (debit, credit, currency), the
rate to the functional currency, the functional debit and credit, its kind
(measured, clearing or adjustment) and a reference to a dimension set. Every
line is measured, a home line at rate 1 and a foreign line at its own rate
with its converted books amounts; a tagged line names its set and an untagged
line stores NULL. The line hash is versioned (`HASH_FORMAT`):
a later field appends to the field order under a new format, and books from
before format 2 are not carried forward.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import and_, select, update

from . import models as m
from .common import Ctx, Refusal, new_id, now
from .money import MINOR_UNITS, MoneyError, quantize, to_amount

GENESIS = "0" * 64
ZERO = Decimal("0")
ONE = Decimal("1")
MEASURED = "measured"
OPENING = "opening"
STOCK_OPENING = "stock_opening"
CLOSING = "year_end_close"

# The hashed form, format 2: the header's fields, then each line's, in these orders. A new field is appended to the
# end of its order under a new format; `dimset` (the line's dimension set digest, empty when it has none) stays after
# the rate and the functional amounts.
HASH_FORMAT = 2
HEADER_FIELDS = ("company_id", "seq", "posting_date", "voucher_type", "voucher_id", "memo", "reverses_posting_id",
                 "operation_key", "created_by", "ledger")
LINE_FIELDS = ("line_no", "account_id", "party_id", "debit", "credit", "currency", "rate", "functional_currency",
               "functional_debit", "functional_credit", "kind", "dimset")


@dataclass
class Line:
    """A posting line: the transaction amount, and, for a line in another currency, that currency, the rate to the
    books currency and the books amounts (`_check_lines` computes what is left out and refuses what does not fit).
    `dimensions` names the line's tags, kind name to value name, or nothing when the line is untagged."""
    account_id: str
    debit: Decimal = ZERO
    credit: Decimal = ZERO
    party_id: str | None = None
    currency: str | None = None
    rate: Decimal | None = None
    functional_debit: Decimal | None = None
    functional_credit: Decimal | None = None
    dimensions: dict[str, str] | None = None


@dataclass(frozen=True)
class PostingResult:
    posting_id: str
    seq: int
    hash: str


def account_by_number(ctx: Ctx, number: str) -> dict:
    row = ctx.conn.execute(
        select(m.account).where(m.account.c.company_id == ctx.company_id, m.account.c.number == number)
    ).mappings().first()
    if row is None:
        raise Refusal(f"Account {number} does not exist in {ctx.company_name}.", "no_account")
    return dict(row)


# A role in the owner's words, so a refusal never shows a column value; a role not named here is its own name.
ROLE_WORDS = {
    "payable": "accounts payable",
    "opening_balance": "opening balance equity",
    "stock_adjustment": "stock adjustment",
    "stock_write_off": "inventory write-off",
    "stock": "inventory",
    "cost_of_goods_sold": "cost of goods sold",
    "stock_received_not_billed": "stock received not billed",
    "sales_returns": "sales returns",
    "retained_earnings": "retained earnings",
    "exchange_gain_loss_realised": "realized exchange gain or loss",
    "exchange_gain_loss_unrealised": "unrealized exchange gain or loss",
    "opening_clearing": "temporary opening",
}


def account_by_type(ctx: Ctx, account_type: str) -> dict:
    """The company's one account with this role that is not a group and not frozen. It never chooses: none, only
    frozen ones, or more than one is a refusal. A caller that holds several by design names its account itself."""
    rows = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.account_type == account_type,
        m.account.c.is_group.is_(False)).order_by(m.account.c.number)).mappings().all()
    words = ROLE_WORDS.get(account_type, account_type)
    live = [r for r in rows if not r["frozen"]]
    if len(live) == 1:
        return dict(live[0])
    if live:
        raise Refusal(f"{ctx.company_name} has more than one {words} account; say which one.",
                      f"several_{account_type}_accounts")
    if rows:
        raise Refusal(f"{rows[0]['number']} {rows[0]['name']} is frozen.", "frozen_account")
    raise Refusal(f"{ctx.company_name} has no {words} account.", f"no_{account_type}_account")


def cash_account(ctx: Ctx) -> dict:
    """Cash is identified by its normalised name, never by the bank role or account number."""
    rows = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.is_group.is_(False))
        .order_by(m.account.c.number)).mappings().all()
    rows = [r for r in rows if " ".join(r["name"].split()).lower() == "cash on hand"]
    live = [r for r in rows if not r["frozen"]]
    if len(live) == 1:
        return dict(live[0])
    if live:
        names = ", ".join(f"{r['number']} {r['name']}" for r in live)
        raise Refusal(f"{ctx.company_name} has more than one Cash on Hand account: {names}; say which one.",
                      "several_cash_accounts")
    if rows:
        raise Refusal(f"{rows[0]['number']} {rows[0]['name']} is frozen.", "frozen_account")
    raise Refusal(f"{ctx.company_name} has no Cash on Hand account.", "no_cash_account")


def _for_update(ctx: Ctx, query):
    from . import dialect

    return dialect.for_update(ctx, query)


for_update = _for_update  # a plugin locks its own rows the same way (FOR UPDATE)


def _for_share(conn, query):
    """FOR SHARE (a principal's row at a card commit)."""
    from . import dialect

    return dialect.for_share(conn, query)


def _lock_head(ctx: Ctx) -> dict:
    head = m.posting_chain_head
    row = ctx.conn.execute(_for_update(ctx, select(head).where(head.c.company_id == ctx.company_id))).mappings().first()
    if row is None:
        raise Refusal("That company does not exist.", "no_company")
    return dict(row)


def lock_chain(ctx: Ctx) -> None:
    """Take the company's chain-head lock first, for a caller that locks its own rows before posting
    (the ledger's lock order: the chain head, then the period; `post` takes it again harmlessly)."""
    _lock_head(ctx)


def find_period(ctx: Ctx, posting_date: date, *, lock: bool = False) -> dict:
    fp = m.fiscal_period
    q = select(fp).where(fp.c.company_id == ctx.company_id, fp.c.start_date <= posting_date,
                         fp.c.end_date >= posting_date)
    row = ctx.conn.execute(_for_update(ctx, q) if lock else q).mappings().first()
    if row is None:
        # a day after the last fiscal year is fixed by opening the next year; a day before the books is not
        last_end = ctx.conn.execute(select(m.fiscal_year.c.end_date).where(
            m.fiscal_year.c.company_id == ctx.company_id).order_by(m.fiscal_year.c.end_date.desc()).limit(1)).scalar()
        after = {"next_action": "open_fiscal_year"} if last_end is not None and posting_date > last_end else {}
        raise Refusal(f"There is no accounting period for {posting_date.isoformat()}.", "no_period", **after)
    return dict(row)


def open_period(ctx: Ctx, posting_date: date, *, lock: bool = False) -> dict:
    row = find_period(ctx, posting_date, lock=lock)
    if row["status"] != "open":
        raise Refusal(f"The period containing {posting_date.isoformat()} is {row['status']}.", "period_closed")
    return row


def _writer_lock_periods(ctx: Ctx) -> None:
    """Status changes take the company's chain head first, like a posting and a
    close, so every path locks in one order (head, year, periods) and a
    transaction that unlocks a period and then posts cannot deadlock against a
    close."""
    _lock_head(ctx)


def set_period_status(ctx: Ctx, period_id: str, status: str) -> None:
    """Open or lock a period. Takes the chain head, then the period row, the
    order every writer uses. The status is reread under the lock: `closed` is
    terminal, and only `close_year` closes."""
    if status not in ("open", "locked"):
        raise Refusal("A period is closed only by closing its fiscal year.", "close_by_year")
    fp = m.fiscal_period
    _writer_lock_periods(ctx)
    row = ctx.conn.execute(_for_update(ctx, select(fp).where(
        fp.c.id == period_id, fp.c.company_id == ctx.company_id))).mappings().first()
    if row is None:
        raise Refusal("That period does not exist.", "no_period")
    if row["status"] == "closed":
        raise Refusal("That period is closed with its fiscal year, and stays closed.", "period_closed")
    ctx.conn.execute(update(fp).where(fp.c.id == period_id).values(status=status))


_LOCKEDNESS = {"open": 0, "locked": 1, "closed": 2}


def lock_through(ctx: Ctx, through: date) -> int:
    """Freeze the books through `through`, which must be a period's last day:
    every open period ending on or before it is locked. Locks run forward
    without gaps (closed, then locked, then open, in date order), so a lock
    that would leave an open period before a locked one is refused. Returns
    how many periods it locked."""
    fp = m.fiscal_period
    _writer_lock_periods(ctx)
    rows = [dict(r) for r in ctx.conn.execute(_for_update(ctx, select(fp).where(
        fp.c.company_id == ctx.company_id).order_by(fp.c.start_date))).mappings()]
    if not any(r["end_date"] == through for r in rows):
        holding = next((r for r in rows if r["start_date"] <= through <= r["end_date"]), None)
        if holding is None:
            raise Refusal(f"There is no accounting period for {through.isoformat()}.", "no_period")
        before = [r for r in rows if r["end_date"] < holding["start_date"]]
        options = f"through {holding['end_date']:%d %B %Y}, the end of that period"
        if before:
            options += f", or through {before[-1]['end_date']:%d %B %Y}"
        raise Refusal(f"The books freeze through the end of a period: {options}.", "freeze_not_period_end")
    after = [_LOCKEDNESS["locked"] if r["end_date"] <= through and r["status"] == "open" else _LOCKEDNESS[r["status"]]
             for r in rows]
    if any(a < b for a, b in zip(after, after[1:])):
        raise Refusal("That freeze would leave an open period before a locked one; locks run forward in order.",
                      "freeze_gap")
    targets = [r["id"] for r in rows if r["end_date"] <= through and r["status"] == "open"]
    if targets:
        ctx.conn.execute(update(fp).where(fp.c.id.in_(targets)).values(status="locked"))
    return len(targets)


def _parse(ctx: Ctx, value) -> Decimal:
    return _parse_at(value, ctx.currency)


def _parse_at(value, currency: str) -> Decimal:
    try:
        return to_amount(value, currency)
    except MoneyError as exc:
        raise Refusal(f"An amount is not valid: {exc}.", "bad_amount") from None


_RATE_SHAPE = re.compile(r"^(0|[1-9][0-9]*)(\.[0-9]{1,8})?$")


def _parse_rate(value) -> Decimal:
    """A conversion rate: positive, at most 8 decimals, Decimal-normalized (no trailing zeros), as stored."""
    if isinstance(value, (bool, float)):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate")
    try:
        number = value if isinstance(value, Decimal) else Decimal(value.strip() if isinstance(value, str) else value)
    except (InvalidOperation, ValueError, AttributeError, TypeError):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate") from None
    if not number.is_finite():
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate")
    spelling = format(number.normalize(), "f")
    if not _RATE_SHAPE.match(spelling) or not re.search(r"[1-9]", spelling):
        raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate")
    return Decimal(spelling)


def _check_lines(ctx: Ctx, lines: list[Line], *, closing: bool = False) -> list[Line]:
    """`closing` is set only by `_post` for the year's closing entry: its own lines post on a frozen (archived
    or merged) income or expense account; every other posting to a frozen account is refused."""
    from . import dimensions

    if len(lines) < 2:
        raise Refusal("A posting needs at least two lines.", "too_few_lines")
    clean: list[Line] = []
    for ln in lines:
        acc = ctx.conn.execute(select(m.account).where(
            m.account.c.id == ln.account_id, m.account.c.company_id == ctx.company_id)).mappings().first()
        if acc is None:
            raise Refusal("A line uses an account that is not in this company.", "foreign_account")
        if acc["is_group"]:
            raise Refusal(f"{acc['number']} {acc['name']} is a group account; post to one of its accounts.",
                          "group_account")
        if acc["frozen"] and not (closing and acc["root_type"] in ("income", "expense")):
            raise Refusal(f"{acc['number']} {acc['name']} is frozen.", "frozen_account")
        need = {"receivable": "customer", "payable": "supplier"}.get(acc["account_type"])
        if need:
            if ln.party_id is None:
                raise Refusal(f"A {acc['account_type']} line must name a {need}.", f"{acc['account_type']}_needs_party")
            p = ctx.conn.execute(select(m.party).where(
                m.party.c.id == ln.party_id, m.party.c.company_id == ctx.company_id)).mappings().first()
            if p is None or p["kind"] != need:
                raise Refusal(f"A {acc['account_type']} line must name a {need} of this company.", "bad_party")
        elif ln.party_id is not None:
            raise Refusal(f"{acc['number']} {acc['name']} takes no party.", "party_not_allowed")
        dimensions.validate(ctx, ln.dimensions)
        cur = ln.currency or ctx.currency
        debit, credit = _parse_at(ln.debit, cur), _parse_at(ln.credit, cur)
        if (debit > 0) == (credit > 0):
            raise Refusal("Each ledger line is a debit or a credit: one side positive, the other zero.",
                          "one_side_per_line")
        if cur == ctx.currency:
            rate = ONE if ln.rate is None else _parse_rate(ln.rate)
            if rate != ONE:
                raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate")
            fd = _parse(ctx, ln.functional_debit) if ln.functional_debit is not None else debit
            fc = _parse(ctx, ln.functional_credit) if ln.functional_credit is not None else credit
            if fd != debit or fc != credit:
                raise Refusal("The books amount does not match the rate.", "bad_functional")
        else:
            if ln.rate is None:
                raise Refusal("A rate is positive with at most 8 decimals.", "bad_rate")
            rate = _parse_rate(ln.rate)
            want_d, want_c = quantize(debit * rate, ctx.currency), quantize(credit * rate, ctx.currency)
            fd = _parse(ctx, ln.functional_debit) if ln.functional_debit is not None else want_d
            fc = _parse(ctx, ln.functional_credit) if ln.functional_credit is not None else want_c
            if fd != want_d or fc != want_c:
                raise Refusal("The books amount does not match the rate.", "bad_functional")
            if (fd > 0) != (debit > 0) or (fc > 0) != (credit > 0):
                raise Refusal("The books amount does not match the rate.", "bad_functional")
        clean.append(Line(ln.account_id, debit, credit, ln.party_id, currency=cur, rate=rate,
                          functional_debit=fd, functional_credit=fc, dimensions=ln.dimensions))
    total_d = sum((ln.functional_debit for ln in clean), ZERO)
    total_c = sum((ln.functional_credit for ln in clean), ZERO)
    if total_d != total_c:
        raise Refusal(f"Debits ({total_d}) and credits ({total_c}) do not match.", "unbalanced")
    return clean


def balance_with_rounding(ctx: Ctx, lines: list[Line]) -> list[Line]:
    """A document's rounded lines may leave a residue of at most half a unit
    per line; it becomes an explicit line on the rounding account. A larger
    residue is an error in the document, so it is refused. Home lines only: a
    foreign posting balances with its own exchange line."""
    for ln in lines:
        if (ln.currency or ctx.currency) != ctx.currency:
            raise Refusal("A foreign posting balances with its own exchange line.", "foreign_rounding")
    total = sum((_parse(ctx, ln.debit) - _parse(ctx, ln.credit) for ln in lines), ZERO)
    if total == 0:
        return list(lines)
    unit = Decimal(1).scaleb(-MINOR_UNITS[ctx.currency])
    if abs(total) > unit / 2 * len(lines):
        raise Refusal(f"The lines are out of balance by {abs(total)}, more than rounding can explain.", "unbalanced")
    rounding = account_by_type(ctx, "rounding")
    extra = Line(rounding["id"], credit=total) if total > 0 else Line(rounding["id"], debit=-total)
    return [*lines, extra]


def _canonical(header: dict, lines: list[dict]) -> bytes:
    """Format 2: the format, the header's fields and the lines, each in its fixed order (never sorted by name)."""
    body = {"format": HASH_FORMAT, **{f: header[f] for f in HEADER_FIELDS},
            "lines": [{f: ln[f] for f in LINE_FIELDS} for ln in lines]}
    return json.dumps(body, separators=(",", ":")).encode()


def _hash(prev_hash: str, header: dict, lines: list[dict]) -> str:
    return hashlib.sha256(prev_hash.encode() + _canonical(header, lines)).hexdigest()


def _header(company_id, seq, posting_date, voucher_type, voucher_id, memo, reverses, operation_key, actor,
            ledger: str = "general") -> dict:
    return {"company_id": company_id, "seq": seq, "posting_date": posting_date.isoformat(),
            "voucher_type": voucher_type, "voucher_id": voucher_id, "memo": memo, "reverses_posting_id": reverses,
            "operation_key": operation_key, "created_by": actor, "ledger": ledger}


def _amount_text(value) -> str | None:
    return None if value is None else format(value, "f")


def _entry_dict(row, dimset: str) -> dict:
    """A stored (or about to be stored) ledger line in its hashed form; `dimset` is its set's digest, or ''."""
    return {"line_no": row["line_no"], "account_id": row["account_id"], "party_id": row["party_id"],
            "debit": _amount_text(row["debit"]), "credit": _amount_text(row["credit"]), "currency": row["currency"],
            "rate": _amount_text(row["rate"]), "functional_currency": row["functional_currency"],
            "functional_debit": _amount_text(row["functional_debit"]),
            "functional_credit": _amount_text(row["functional_credit"]), "kind": row["kind"], "dimset": dimset}


def _entries(ctx: Ctx, lines: list[Line], currency: str) -> list[dict]:
    """The rows `post` writes: each cleaned line with its currency, rate and functional amounts, measured, naming its
    dimension set (NULL when the line is untagged)."""
    from . import dimensions

    return [{"line_no": i, "account_id": ln.account_id, "party_id": ln.party_id, "debit": ln.debit,
             "credit": ln.credit, "currency": ln.currency, "rate": ln.rate, "functional_currency": currency,
             "functional_debit": ln.functional_debit, "functional_credit": ln.functional_credit, "kind": MEASURED,
             "dimension_set_id": dimensions.set_for(ctx, ln.dimensions)} for i, ln in enumerate(lines, 1)]


# --- dimension sets: insert-only, content-addressed; a tagged line names one by its digest -----------------------

def dimension_content(values: dict[str, str]) -> str:
    """A set's canonical content: the {dimension type: value id} map, sorted, in compact JSON."""
    return json.dumps(dict(sorted(values.items())), separators=(",", ":"))


def dimension_digest(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def dimension_set_holds(content: str, digest: str) -> bool:
    """Whether a stored set's digest is the SHA-256 of its content, and its content the canonical form of a map of
    names to ids: the line hash covers the digest, so the content is checked against it, never trusted."""
    try:
        values = json.loads(content)
    except ValueError:
        return False
    if not isinstance(values, dict) or not all(isinstance(v, str) for v in values.values()):
        return False
    return content == dimension_content(values) and digest == dimension_digest(content)


@dataclass(frozen=True)
class _Closing:
    """The year-end close's own posting: the one exception to the open-period check."""
    fiscal_year_id: str


def _check_closing_target(ctx: Ctx, closing: _Closing, posting_date: date, voucher_type: str,
                          voucher_id: str) -> None:
    fy = ctx.conn.execute(select(m.fiscal_year).where(
        m.fiscal_year.c.id == closing.fiscal_year_id, m.fiscal_year.c.company_id == ctx.company_id)).mappings().first()
    if fy is None or fy["status"] != "open":
        raise Refusal("The closing entry needs this company's open fiscal year.", "closing_target")
    if voucher_type != CLOSING or voucher_id != fy["id"] or posting_date != fy["end_date"]:
        raise Refusal("The closing entry is dated the year's last day and names that year.", "closing_target")
    period = find_period(ctx, posting_date, lock=True)
    last = ctx.conn.execute(select(m.fiscal_period).where(m.fiscal_period.c.fiscal_year_id == fy["id"])
                            .order_by(m.fiscal_period.c.start_date.desc()).limit(1)).mappings().first()
    if period["id"] != last["id"] or period["status"] != "locked":
        raise Refusal("The closing entry goes into the year's last period, locked.", "closing_target")


def _check_opening_order(ctx: Ctx, posting_date: date, voucher_type: str, lines: list[Line]) -> None:
    """Check opening balances and posting date order under the chain-head lock."""
    p = m.posting
    if voucher_type == OPENING:
        roots = ctx.conn.execute(select(m.account.c.root_type).where(
            m.account.c.id.in_([ln.account_id for ln in lines]))).scalars().all()
        if any(r in ("income", "expense") for r in roots):
            raise Refusal("An opening entry carries balance sheet balances only, never income or expense.",
                          "opening_pl")
        first = ctx.conn.execute(select(m.fiscal_year).where(m.fiscal_year.c.company_id == ctx.company_id)
                                 .order_by(m.fiscal_year.c.start_date).limit(1)).mappings().first()
        if first is None or not first["start_date"] <= posting_date <= first["end_date"]:
            raise Refusal("An opening entry is dated in the company's first fiscal year.", "opening_year")
        if ctx.conn.execute(select(p.c.id).where(
                p.c.company_id == ctx.company_id,
                p.c.voucher_type.notin_([OPENING, STOCK_OPENING, STOCK_OPENING + ":reversal"]),
                p.c.posting_date < posting_date).limit(1)).first():
            raise Refusal("An opening entry cannot come after entries dated before it.", "opening_after_entries")
    elif ctx.conn.execute(select(p.c.id).where(p.c.company_id == ctx.company_id, p.c.voucher_type == OPENING,
                                               p.c.posting_date > posting_date).limit(1)).first():
        raise Refusal("That date is before the opening balances; entries start on or after them.",
                      "before_opening")


def check_post(ctx: Ctx, posting_date: date, voucher_type: str, voucher_id: str | None,
               lines: list[Line], *, _opening_preview: bool = False) -> list[Line]:
    """Every refusal `post` can raise before its first write, without writing and without a lock, so a preview can
    refuse a card for a posting the books would refuse. `voucher_id` None is a
    document not yet created (an invoice created and submitted in one card): it cannot already be in the books, so
    the duplicate check is skipped here and run by `post` with the real id. Returns the cleaned lines."""
    if voucher_type == CLOSING:
        raise Refusal("A year-end closing entry is made only by closing the year.", "closing_voucher")
    open_period(ctx, posting_date)
    clean = _check_lines(ctx, lines)
    from .payables import check_payable_source

    if _opening_preview and voucher_type == OPENING:
        check_payable_source(ctx, voucher_type, clean, preview=True)
    else:
        check_payable_source(ctx, voucher_type, clean)
    from .receivables import check_receivable_source

    check_receivable_source(ctx, voucher_type, clean, preview=_opening_preview and voucher_type == OPENING)
    _check_opening_order(ctx, posting_date, voucher_type, clean)
    from .integration import account_codes, system_of_record

    mode, external = system_of_record(ctx, "accounting")
    if mode == "external":
        account_codes(ctx, external, [ln.account_id for ln in clean])
    if voucher_id is not None and ctx.conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == voucher_type,
            m.posting.c.voucher_id == voucher_id)).first():
        raise Refusal("That document is already in the books.", "duplicate_voucher")
    return clean


def post(ctx: Ctx, posting_date: date, voucher_type: str, voucher_id: str, lines: list[Line], *,
         memo: str | None = None, operation_key: str | None = None,
         _reverses: str | None = None) -> PostingResult:
    check_post(ctx, posting_date, voucher_type, voucher_id, lines)  # the preview's checks, the same code
    return _post(ctx, posting_date, voucher_type, voucher_id, lines, memo=memo, operation_key=operation_key,
                 reverses=_reverses, closing=None)


def _post(ctx: Ctx, posting_date: date, voucher_type: str, voucher_id: str, lines: list[Line], *,
          memo: str | None, operation_key: str | None, reverses: str | None,
          closing: _Closing | None) -> PostingResult:
    head = _lock_head(ctx)
    if closing is None:
        open_period(ctx, posting_date, lock=True)
    else:
        _check_closing_target(ctx, closing, posting_date, voucher_type, voucher_id)
    clean = _check_lines(ctx, lines, closing=True) if closing is not None else _check_lines(ctx, lines)
    from .payables import check_payable_source

    check_payable_source(ctx, voucher_type, clean)
    from .receivables import check_receivable_source

    check_receivable_source(ctx, voucher_type, clean)
    _check_opening_order(ctx, posting_date, voucher_type, clean)
    # The ledger kind comes only from the system of record, read under the head lock.
    from .integration import account_codes, stage_outbound_posting, system_of_record

    mode, external = system_of_record(ctx, "accounting")
    kind = "sub" if mode == "external" else "general"
    codes = account_codes(ctx, external, [ln.account_id for ln in clean]) if kind == "sub" else {}
    p = m.posting
    if ctx.conn.execute(select(p.c.id).where(p.c.company_id == ctx.company_id, p.c.voucher_type == voucher_type,
                                             p.c.voucher_id == voucher_id)).first():
        raise Refusal("That document is already in the books.", "duplicate_voucher")
    seq = head["last_seq"] + 1
    header = _header(ctx.company_id, seq, posting_date, voucher_type, voucher_id, memo, reverses,
                     operation_key, ctx.actor, kind)
    entries = _entries(ctx, clean, ctx.currency)
    named = {e["dimension_set_id"] for e in entries if e["dimension_set_id"] is not None}
    digests: dict[str, str] = {}
    if named:
        ds = m.dimension_set
        digests = dict(ctx.conn.execute(select(ds.c.id, ds.c.digest).where(
            ds.c.company_id == ctx.company_id, ds.c.id.in_(named))).all())
    digest = _hash(head["last_hash"], header,
                   [_entry_dict(e, digests.get(e["dimension_set_id"], "")) for e in entries])
    pid = new_id()
    ctx.conn.execute(p.insert().values(
        id=pid, company_id=ctx.company_id, seq=seq, posting_date=posting_date, voucher_type=voucher_type,
        voucher_id=voucher_id, memo=memo, reverses_posting_id=reverses, operation_key=operation_key,
        created_at=now(), created_by=ctx.actor, prev_hash=head["last_hash"], hash=digest, ledger=kind,
        hash_format=HASH_FORMAT))
    for e in entries:
        ctx.conn.execute(m.ledger_entry.insert().values(id=new_id(), company_id=ctx.company_id, posting_id=pid, **e))
    ctx.conn.execute(update(m.posting_chain_head).where(m.posting_chain_head.c.company_id == ctx.company_id)
                     .values(last_seq=seq, last_hash=digest))
    if kind == "sub":  # the outbound journal, in the posting's own transaction
        body = {"date": posting_date.isoformat(), "memo": memo, "voucher_type": voucher_type,
                "voucher_id": voucher_id,
                "lines": [{"account": codes[ln.account_id], "debit": format(ln.debit, "f"),
                           "credit": format(ln.credit, "f"), "currency": ctx.currency} for ln in clean]}
        stage_outbound_posting(ctx, external, pid, operation_key or f"{voucher_type}:{voucher_id}", body)
    ctx.extra.setdefault("posted_seqs", []).append(seq)  # what an approved commit tells of its own postings
    return PostingResult(pid, seq, digest)


def posting_for_voucher(ctx: Ctx, voucher_type: str, voucher_id: str) -> dict:
    row = ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == voucher_type,
        m.posting.c.voucher_id == voucher_id)).mappings().first()
    if row is None:
        raise Refusal("There is nothing in the books to reverse for that document.", "nothing_to_reverse")
    return dict(row)


def check_reverse(ctx: Ctx, posting_id: str, reversal_date: date) -> list[Line]:
    """Every refusal `reverse` can raise before its first write, without writing and without a lock:
    its own checks, then `check_post` on the mirrored lines. Returns the mirrored lines."""
    orig, mirror = _reversal_of(ctx, posting_id, reversal_date)
    return check_post(ctx, reversal_date, orig["voucher_type"] + ":reversal", orig["voucher_id"], mirror)


def _reversal_of(ctx: Ctx, posting_id: str, reversal_date: date) -> tuple[dict, list[Line]]:
    orig = ctx.conn.execute(select(m.posting).where(
        m.posting.c.id == posting_id, m.posting.c.company_id == ctx.company_id)).mappings().first()
    if orig is None:
        raise Refusal("There is nothing in the books to reverse for that document.", "nothing_to_reverse")
    if orig["reverses_posting_id"] is not None:
        raise Refusal("That entry is itself a reversal.", "reversal_of_reversal")
    if orig["voucher_type"] == CLOSING:
        raise Refusal("A year-end closing entry is not reversed; reopening a closed year is not available.",
                      "closing_not_reversed")
    if reversal_date < orig["posting_date"]:
        raise Refusal("A reversal cannot be dated before the entry it reverses.", "reversal_before_original")
    if ctx.conn.execute(select(m.posting.c.id).where(m.posting.c.reverses_posting_id == posting_id)).first():
        raise Refusal("That document has already been reversed.", "already_reversed")
    le = m.ledger_entry
    rows = ctx.conn.execute(select(le).where(le.c.posting_id == posting_id).order_by(le.c.line_no)).mappings().all()
    named = {r["dimension_set_id"] for r in rows if r["dimension_set_id"] is not None}
    tags: dict[str, dict[str, str]] = {}
    if named:
        ds = m.dimension_set
        contents = dict(ctx.conn.execute(select(ds.c.id, ds.c.content).where(
            ds.c.company_id == ctx.company_id, ds.c.id.in_(named))).all())
        want = {vid for content in contents.values() for vid in json.loads(content).values()}
        names: dict[str, str] = {}
        if want:
            names = dict(ctx.conn.execute(select(m.dimension_value.c.id, m.dimension_value.c.name).where(
                m.dimension_value.c.company_id == ctx.company_id, m.dimension_value.c.id.in_(want))).all())
        tags = {sid: {kind: names[vid] for kind, vid in json.loads(content).items()}
                for sid, content in contents.items()}
    _check_mirror_live(ctx, rows, tags)
    return orig, [Line(r["account_id"], debit=r["credit"], credit=r["debit"], party_id=r["party_id"],
                       currency=r["currency"], rate=r["rate"], functional_debit=r["functional_credit"],
                       functional_credit=r["functional_debit"],
                       dimensions=tags[r["dimension_set_id"]] if r["dimension_set_id"] is not None else None)
                for r in rows]


UNDO_WAY_ON = ("An undo posts the exact mirror of the original lines, so it cannot post now. To correct the entry, "
               "record a journal entry by hand that reverses it on the accounts and tags in use now.")


def _merged_on(ctx: Ctx, account_id: str) -> date | None:
    """The company day the merge of an account was recorded, from its audit row; None when none is kept."""
    from zoneinfo import ZoneInfo

    at = ctx.conn.execute(select(m.audit_log.c.at).where(
        m.audit_log.c.company_id == ctx.company_id, m.audit_log.c.action == "merge_accounts",
        m.audit_log.c.document_type == "account", m.audit_log.c.document_id == account_id)
        .order_by(m.audit_log.c.at.desc()).limit(1)).scalar()
    if at is None:
        return None
    zone = (ctx.extra or {}).get("time_zone")
    return at.astimezone(ZoneInfo(zone)).date() if zone else at.date()


def _check_mirror_live(ctx: Ctx, rows, tags: dict[str, dict[str, str]]) -> None:
    """An undo mirrors the original lines exactly, so it never follows a merged account or a frozen tag: it fails
    closed, with words that name the account (merged into which live account, on which day, or archived) or the tag
    and its state, and the way on. The same refusals as `_check_lines`, which the mirror meets next."""
    for r in rows:
        acc = ctx.conn.execute(select(m.account).where(
            m.account.c.id == r["account_id"], m.account.c.company_id == ctx.company_id)).mappings().first()
        if acc is None or not acc["frozen"]:
            continue
        label = f"{acc['number']} {acc['name']}"
        if acc["merged_into_id"] is not None:
            into = ctx.conn.execute(select(m.account.c.number, m.account.c.name).where(
                m.account.c.id == acc["merged_into_id"], m.account.c.company_id == ctx.company_id)).first()
            when = _merged_on(ctx, acc["id"])
            state = f"is merged into {into.number} {into.name}" + (f" on {when:%d %b %Y}" if when else "")
        else:
            state = "is archived"
        raise Refusal(f"{label} {state}. {UNDO_WAY_ON}", "frozen_account")
    for sid in {r["dimension_set_id"] for r in rows if r["dimension_set_id"] is not None}:
        for kind_name, value_name in sorted(tags[sid].items()):
            frozen = ctx.conn.execute(select(m.dimension_value.c.frozen).join(
                m.dimension_type, (m.dimension_type.c.id == m.dimension_value.c.type_id)
                & (m.dimension_type.c.company_id == m.dimension_value.c.company_id)).where(
                m.dimension_value.c.company_id == ctx.company_id, m.dimension_type.c.name == kind_name,
                m.dimension_value.c.name == value_name)).scalar()
            if frozen:
                raise Refusal(f"The {kind_name} tag {value_name} is frozen. {UNDO_WAY_ON} Or unfreeze the tag "
                              "first, then undo.", "dimension_value_frozen")


def reverse(ctx: Ctx, posting_id: str, reversal_date: date) -> PostingResult:
    """A mirror posting (debits and credits swapped), dated `reversal_date`,
    linked to the original. The original is never touched; a posting is
    reversed at most once (a unique index), and a reversal is never reversed."""
    orig, mirror = _reversal_of(ctx, posting_id, reversal_date)  # the same checks as check_reverse
    return post(ctx, reversal_date, orig["voucher_type"] + ":reversal", orig["voucher_id"], mirror,
                memo=f"reverses posting {orig['seq']}", _reverses=posting_id)


def _posting_hash(conn, row, prev: str) -> str | None:
    """The hash a stored posting's rows give after `prev`, or None when it has none: a format this engine does not
    know, or a line naming a dimension set that is not in the posting's company or whose digest does not hold for
    its content (the set's digest is recomputed, never taken as stored)."""
    if row["hash_format"] != HASH_FORMAT:
        return None
    le, ds = m.ledger_entry, m.dimension_set
    lines = conn.execute(select(le).where(le.c.posting_id == row["id"]).order_by(le.c.line_no)).mappings().all()
    named = {r["dimension_set_id"] for r in lines if r["dimension_set_id"] is not None}
    digests: dict[str, str] = {}
    if named:
        for s in conn.execute(select(ds).where(ds.c.company_id == row["company_id"], ds.c.id.in_(named))).mappings():
            if not dimension_set_holds(s["content"], s["digest"]):
                return None
            digests[s["id"]] = s["digest"]
        if set(digests) != named:
            return None
    header = _header(row["company_id"], row["seq"], row["posting_date"], row["voucher_type"], row["voucher_id"],
                     row["memo"], row["reverses_posting_id"], row["operation_key"], row["created_by"], row["ledger"])
    return _hash(prev, header, [_entry_dict(r, digests.get(r["dimension_set_id"], "")) for r in lines])


def verify_chain(conn, company_id: str) -> int | None:
    """The seq of the first posting whose link or hash does not verify (or the
    head's seq when the head does not match the chain); None when all verify.
    Every dimension set a line names is checked against its digest on the way."""
    p = m.posting
    prev, last_seq = GENESIS, 0
    for row in conn.execute(select(p).where(p.c.company_id == company_id).order_by(p.c.seq)).mappings():
        if row["seq"] != last_seq + 1 or row["prev_hash"] != prev or _posting_hash(conn, row, prev) != row["hash"]:
            return row["seq"]
        prev, last_seq = row["hash"], row["seq"]
    head = conn.execute(select(m.posting_chain_head).where(
        m.posting_chain_head.c.company_id == company_id)).mappings().first()
    if head is None or head["last_seq"] != last_seq or head["last_hash"] != prev:
        return (head or {}).get("last_seq", last_seq)
    return None


def trial_balance_difference(ctx: Ctx) -> Decimal:
    rows = ctx.conn.execute(select(m.ledger_entry.c.functional_debit, m.ledger_entry.c.functional_credit).where(
        m.ledger_entry.c.company_id == ctx.company_id)).all()
    return sum((r.functional_debit - r.functional_credit for r in rows), ZERO)


def balance(ctx: Ctx, account_id: str, as_of: date) -> Decimal:
    """Debit minus credit on an account, in books amounts, from postings dated on or before
    `as_of` (a later reversal does not change an earlier as-of balance)."""
    le, p = m.ledger_entry, m.posting
    rows = ctx.conn.execute(select(le.c.functional_debit, le.c.functional_credit).join(
        p, and_(p.c.id == le.c.posting_id)).where(
        le.c.company_id == ctx.company_id, le.c.account_id == account_id, p.c.posting_date <= as_of)).all()
    return sum((r.functional_debit - r.functional_credit for r in rows), ZERO)


# The refusal sentences of `close_year`, held once: the year-end close preview refuses with these same
# sentences and codes, so the preview never says what the close would not.
NO_YEAR = "That fiscal year is not in this company's books."
EARLIER_YEAR_OPEN = "An earlier fiscal year is still open; years close in order."
NO_NEXT_YEAR = "Create the next fiscal year first; it is where the year carries forward."
RETAINED_EARNINGS_NONE = "The company needs exactly one retained earnings account to close a year."
RETAINED_EARNINGS_BAD = "The retained earnings account must be an equity account, not a group and not frozen."
CHAIN_BROKEN = "The books' chain does not verify; a year is not closed on books that fail it."
TRIAL_BALANCE = "The trial balance does not balance; a year is not closed on it."


def year_closed_words(label) -> str:
    """The refusal sentence for a fiscal year that is already closed."""
    return f"Fiscal year {label} is already closed."


def periods_not_locked_words(start_date: date, status: str) -> str:
    """The refusal sentence for a year with a period not locked: the first such period's start and status."""
    return f"Lock every period of the year first: the period starting {start_date:%d %b %Y} is {status}."


def close_year(ctx: Ctx, fiscal_year_id: str) -> PostingResult | None:
    """Close a fiscal year. Locks, in this
    fixed order: the chain head, the year, its periods by date. Writes the
    closing posting (none when every income and expense balance is zero),
    closes the periods and the year, and records the close; or refuses and
    writes nothing."""
    fy_t, fp = m.fiscal_year, m.fiscal_period
    _lock_head(ctx)
    fy = ctx.conn.execute(_for_update(ctx, select(fy_t).where(
        fy_t.c.id == fiscal_year_id, fy_t.c.company_id == ctx.company_id))).mappings().first()
    if fy is None:
        raise Refusal(NO_YEAR, "no_year")
    if fy["status"] != "open":
        raise Refusal(year_closed_words(fy["label"]), "year_closed")
    if ctx.conn.execute(select(fy_t.c.id).where(fy_t.c.company_id == ctx.company_id, fy_t.c.status != "closed",
                                                fy_t.c.start_date < fy["start_date"]).limit(1)).first():
        raise Refusal(EARLIER_YEAR_OPEN, "earlier_year_open")
    periods = [dict(r) for r in ctx.conn.execute(_for_update(ctx, select(fp).where(
        fp.c.fiscal_year_id == fiscal_year_id).order_by(fp.c.start_date))).mappings()]
    not_locked = [r for r in periods if r["status"] != "locked"]
    if not_locked:
        r = not_locked[0]
        raise Refusal(periods_not_locked_words(r["start_date"], r["status"]), "periods_not_locked")
    if not ctx.conn.execute(select(fy_t.c.id).where(fy_t.c.company_id == ctx.company_id,
                                                    fy_t.c.start_date > fy["end_date"]).limit(1)).first():
        raise Refusal(NO_NEXT_YEAR, "no_next_year", next_action="open_fiscal_year")
    re_rows = ctx.conn.execute(select(m.account).where(m.account.c.company_id == ctx.company_id,
                                                       m.account.c.account_type == "retained_earnings")).mappings().all()
    if len(re_rows) != 1:
        raise Refusal(RETAINED_EARNINGS_NONE, "retained_earnings")
    re_acc = re_rows[0]
    if re_acc["root_type"] != "equity" or re_acc["is_group"] or re_acc["frozen"]:
        raise Refusal(RETAINED_EARNINGS_BAD, "retained_earnings")
    if verify_chain(ctx.conn, ctx.company_id) is not None:
        raise Refusal(CHAIN_BROKEN, "chain_broken")
    if trial_balance_difference(ctx) != 0:
        raise Refusal(TRIAL_BALANCE, "trial_balance")
    le, p, acc = m.ledger_entry, m.posting, m.account
    rows = ctx.conn.execute(select(acc.c.id, acc.c.number, acc.c.name, acc.c.frozen, le.c.functional_debit,
                                   le.c.functional_credit)
                            .join(le, le.c.account_id == acc.c.id).join(p, p.c.id == le.c.posting_id)
                            .where(acc.c.company_id == ctx.company_id, acc.c.root_type.in_(("income", "expense")),
                                   p.c.posting_date <= fy["end_date"])).all()
    balances: dict[str, Decimal] = {}
    names: dict[str, tuple] = {}
    for r in rows:
        balances[r.id] = balances.get(r.id, ZERO) + r.functional_debit - r.functional_credit
        names[r.id] = (r.number, r.name, r.frozen)
    lines: list[Line] = []
    for aid in sorted(balances, key=lambda a: names[a][0]):
        bal = balances[aid]
        if bal == 0:
            continue
        lines.append(Line(aid, credit=bal) if bal > 0 else Line(aid, debit=-bal))
    net = sum(balances.values(), ZERO)  # debit minus credit: negative is a profit
    if net != 0:
        lines.append(Line(re_acc["id"], credit=-net) if net < 0 else Line(re_acc["id"], debit=net))
    result = None
    if lines:
        result = _post(ctx, fy["end_date"], CLOSING, fy["id"], lines, memo=f"closes fiscal year {fy['label']}",
                       operation_key=None, reverses=None, closing=_Closing(fy["id"]))
    ctx.conn.execute(update(fp).where(fp.c.fiscal_year_id == fiscal_year_id).values(status="closed"))
    ctx.conn.execute(update(fy_t).where(fy_t.c.id == fiscal_year_id).values(status="closed"))
    ctx.conn.execute(m.fiscal_year_close.insert().values(
        company_id=ctx.company_id, fiscal_year_id=fiscal_year_id,
        closing_posting_id=result.posting_id if result else None, closed_by=ctx.actor, closed_at=now()))
    return result
