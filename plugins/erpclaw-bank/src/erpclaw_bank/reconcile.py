"""Reconcile a bank account for a month, and explain the difference.

`reconcile_account` matches a draft statement's lines to the books lines on
one bank account up to a statement date and closing balance. It writes links,
clearance dates and, only when the difference is zero, the checkpoint row. It
never posts a ledger line. `explain_difference` reads the same figures
without a card.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.accounts import merged_ids
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.money import MoneyError, to_amount
from erpclaw_core.payables import paying_account

from . import tables as t
from . import rule_match
from .matcher import BooksLine, Proposal, StatementLine, propose_matches

CARD_CAP = 20
BOOKS_LINE = "No ledger lines post; matching only links lines and stores the checkpoint."
UNMATCHED_TAIL = "no match \u2014 categorise under transactions"


class ExplicitPair(Input):
    line_no: int = Field(description="A statement line number.")
    books_ref: str = Field(min_length=1, max_length=200, description="A books line ref like 12.1.")


class ReconcileAccount(Input):
    account: str = Field(min_length=1, max_length=200,
                         description="The bank account to reconcile, by name or number.")
    statement: str = Field(min_length=1, max_length=200,
                           description="The imported statement name, e.g. january.csv.")
    statement_date: date = Field(description="The statement date, YYYY-MM-DD.")
    closing_balance: str = Field(min_length=1, max_length=80,
                                 description="The closing balance on the statement as exact decimal text, e.g. 5008.00.")
    matches: list[ExplicitPair] | None = Field(
        default=None,
        description="Explicit matches the owner stated; each pairs a statement line number with a books line ref like 12.1.")


class ExplainDifference(Input):
    account: str = Field(min_length=1, max_length=200,
                         description="The bank account to reconcile, by name or number.")
    statement: str = Field(min_length=1, max_length=200,
                           description="The imported statement name, e.g. january.csv.")
    closing_balance: str = Field(min_length=1, max_length=80,
                                 description="The closing balance on the statement as exact decimal text, e.g. 5008.00.")


def _token(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def _lines_word(count: int) -> str:
    return "1 line" if count == 1 else f"{count} lines"


def _signed(entry: dict) -> Decimal:
    return Decimal(entry["functional_debit"]) - Decimal(entry["functional_credit"])


@dataclass
class Candidate:
    entry_id: str
    ref: str
    day: date
    amount: Decimal
    posting_id: str
    line_no: int
    voucher: str
    allocated: Decimal


@dataclass
class StmtLine:
    id: str
    line_no: int
    day: date
    amount: Decimal
    description: str
    status: str
    reference: str | None


@dataclass
class Kept:
    line_no: int
    stmt_amount: Decimal
    ref: str
    allocate: Decimal
    posting_id: str
    books_line_no: int
    statement_line_id: str


@dataclass
class ReconcilePlan:
    account: dict
    statement: dict
    statement_date: date
    closing: Decimal
    start: Decimal
    checkpoint: date | None
    books_total: Decimal
    books_count: int
    statement_total: Decimal
    kept: list[Kept]
    proposals: list[Proposal]
    remainders: dict[int, Decimal]
    unmatched: list[StmtLine]
    to_match_ids: list[str]
    candidates: list[Candidate]
    stmt_lines: list[StmtLine]
    difference: Decimal


def _statements_for(ctx: Ctx, account_id: str, name: str) -> list[dict]:
    rows = ctx.conn.execute(select(t.statement).where(
        t.statement.c.company_id == ctx.company_id, t.statement.c.account_id == account_id,
        t.statement.c.name == name).order_by(
        t.statement.c.created_at.desc(), t.statement.c.id.desc())).mappings().all()
    return [dict(r) for r in rows]


def _closing(ctx: Ctx, value: str, field: str = "closing_balance") -> Decimal:
    try:
        return to_amount(value, ctx.currency, allow_negative=True)
    except MoneyError:
        raise Refusal(f"The closing balance is not a plain amount in {ctx.currency}.",
                      "bad_amount", field=field) from None


def _latest_run(ctx: Ctx, account_id: str) -> dict | None:
    row = ctx.conn.execute(select(t.run).where(
        t.run.c.company_id == ctx.company_id, t.run.c.account_id == account_id).order_by(
        t.run.c.statement_date.desc(), t.run.c.created_at.desc(),
        t.run.c.id.desc()).limit(1)).mappings().first()
    return dict(row) if row is not None else None


def _on_account(ctx: Ctx, account_id: str):
    """The ledger lines of the account and of every account merged into it."""
    return m.ledger_entry.c.account_id.in_(merged_ids(ctx, account_id))


def _opening_sum(ctx: Ctx, account_id: str) -> Decimal:
    le, p = m.ledger_entry, m.posting
    rows = ctx.conn.execute(select(le.c.functional_debit, le.c.functional_credit)
                            .join(p, p.c.id == le.c.posting_id).where(
        le.c.company_id == ctx.company_id, _on_account(ctx, account_id),
        p.c.voucher_type == ledger.OPENING)).all()
    return sum((r.functional_debit - r.functional_credit for r in rows), Decimal(0))


def _earliest_start(ctx: Ctx) -> date | None:
    return ctx.conn.execute(select(m.fiscal_period.c.start_date).where(
        m.fiscal_period.c.company_id == ctx.company_id).order_by(
        m.fiscal_period.c.start_date, m.fiscal_period.c.id).limit(1)).scalar_one_or_none()


def _books_range(ctx: Ctx, account_id: str, checkpoint: date | None,
                 through: date) -> list[dict]:
    le, p = m.ledger_entry, m.posting
    query = (select(le, p.c.seq, p.c.posting_date, p.c.voucher_type)
             .join(p, p.c.id == le.c.posting_id).where(
        le.c.company_id == ctx.company_id, _on_account(ctx, account_id),
        p.c.posting_date <= through, p.c.voucher_type != ledger.OPENING))
    if checkpoint is not None:
        query = query.where(p.c.posting_date > checkpoint)
    query = query.order_by(p.c.posting_date, p.c.seq, le.c.line_no)
    return [dict(r) for r in ctx.conn.execute(query).mappings()]


def _balance_on(ctx: Ctx, account_id: str, through: date) -> Decimal:
    """The books balance at a date, from every line on or before it."""
    rows = _books_range(ctx, account_id, None, through)
    return _opening_sum(ctx, account_id) + sum((_signed(r) for r in rows), Decimal(0))


def _backdated_rows(ctx: Ctx, account_id: str, checkpoint: date,
                    run_created, through: date) -> list[dict]:
    """Books lines dated on or before the checkpoint but entered after its run."""
    le, p = m.ledger_entry, m.posting
    upper = checkpoint if checkpoint <= through else through
    query = (select(le, p.c.seq, p.c.posting_date, p.c.voucher_type)
             .join(p, p.c.id == le.c.posting_id).where(
        le.c.company_id == ctx.company_id, _on_account(ctx, account_id),
        p.c.posting_date <= upper, p.c.voucher_type != ledger.OPENING,
        p.c.created_at > run_created))
    query = query.order_by(p.c.posting_date, p.c.seq, le.c.line_no)
    return [dict(r) for r in ctx.conn.execute(query).mappings()]


def _first_candidates(ctx: Ctx, account_id: str, window_end: date) -> list[dict]:
    """The first run's books lines to match: from the start of the earliest period up to the window's end."""
    earliest = _earliest_start(ctx)
    le, p = m.ledger_entry, m.posting
    query = (select(le, p.c.seq, p.c.posting_date, p.c.voucher_type)
             .join(p, p.c.id == le.c.posting_id).where(
        le.c.company_id == ctx.company_id, _on_account(ctx, account_id),
        p.c.posting_date <= window_end, p.c.voucher_type != ledger.OPENING))
    if earliest is not None:
        query = query.where(p.c.posting_date >= earliest)
    query = query.order_by(p.c.posting_date, p.c.seq, le.c.line_no)
    return [dict(r) for r in ctx.conn.execute(query).mappings()]


def _standing(ctx: Ctx, rows: list[dict]) -> list[dict]:
    """The candidate books lines that stand: a line of a posting that was undone, or of the reversal that undid it,
    is never offered to a statement line. The pair still counts in the books total, where it nets to zero."""
    ids = list({r["posting_id"] for r in rows})
    if not ids:
        return rows
    p = m.posting
    undone = set(ctx.conn.execute(select(p.c.reverses_posting_id).where(
        p.c.company_id == ctx.company_id, p.c.reverses_posting_id.in_(ids))).scalars())
    undoing = set(ctx.conn.execute(select(p.c.id).where(
        p.c.company_id == ctx.company_id, p.c.id.in_(ids), p.c.reverses_posting_id.is_not(None))).scalars())
    return [r for r in rows if r["posting_id"] not in undone and r["posting_id"] not in undoing]


def _stmt_lines(ctx: Ctx, statement_id: str) -> list[StmtLine]:
    rows = ctx.conn.execute(select(t.statement_line).where(
        t.statement_line.c.statement_id == statement_id).order_by(
        t.statement_line.c.line_no)).mappings().all()
    return [StmtLine(id=r["id"], line_no=r["line_no"], day=r["line_date"], amount=r["amount"],
                     description=r["description"], status=r["status"],
                     reference=r["reference"]) for r in rows]


def _links_for_statement(ctx: Ctx, statement_id: str) -> list[dict]:
    rows = ctx.conn.execute(select(t.link).join(
        t.statement_line, t.statement_line.c.id == t.link.c.statement_line_id).where(
        t.statement_line.c.statement_id == statement_id)).mappings().all()
    return [dict(r) for r in rows]


def _allocated_map(ctx: Ctx, posting_ids: list[str]) -> dict[tuple[str, int], Decimal]:
    if not posting_ids:
        return {}
    rows = ctx.conn.execute(select(
        t.link.c.posting_id, t.link.c.books_line_no,
        t.link.c.allocated_amount).where(
        t.link.c.company_id == ctx.company_id,
        t.link.c.posting_id.in_(posting_ids))).all()
    out: dict[tuple[str, int], Decimal] = {}
    for posting_id, line_no, amount in rows:
        key = (posting_id, line_no)
        out[key] = out.get(key, Decimal(0)) + Decimal(amount)
    return out


def _held(amount: Decimal, kept: Decimal) -> Decimal:
    """The part of a statement line its kept links hold, never more than the line."""
    return kept if abs(kept) <= abs(amount) else amount


def _stmt_shapes(lines: list[StmtLine], kept_sum: dict[int, Decimal]) -> list[StatementLine]:
    """Matcher rows for unmatched lines, each carrying what its kept links already hold."""
    return [StatementLine(line_no=line.line_no, date=line.day.isoformat(),
                          amount=format(line.amount, "f"), reference=line.reference,
                          description=line.description,
                          allocated=format(_held(line.amount,
                                                 kept_sum.get(line.line_no, Decimal(0))), "f"))
            for line in lines]


def _seq_by_posting(ctx: Ctx, posting_ids: list[str]) -> dict[str, int]:
    if not posting_ids:
        return {}
    rows = ctx.conn.execute(select(m.posting.c.id, m.posting.c.seq).where(
        m.posting.c.id.in_(posting_ids))).all()
    return {r.id: r.seq for r in rows}


def _plan(ctx: Ctx, inp: ReconcileAccount) -> ReconcilePlan:
    account = paying_account(ctx, inp.account, field="account")
    found = _statements_for(ctx, account["id"], inp.statement)
    drafts = [s for s in found if s["status"] == "draft"]
    if not found:
        raise Refusal(f"I can't find statement {inp.statement} for "
                      f"{account['number']} {account['name']}. Import it first?",
                      "statement_unknown", field="statement")
    statement = drafts[0] if drafts else found[0]
    if inp.statement_date > ctx.today:
        raise Refusal("A statement can't be dated in the future.", "future_date",
                      field="statement_date")
    ledger.open_period(ctx, inp.statement_date)
    closing = _closing(ctx, inp.closing_balance)
    if statement["status"] != "draft":
        raise Refusal(f"{statement['name']} is already reconciled.",
                      "statement_already_reconciled", field="statement")
    run = _latest_run(ctx, account["id"])
    if run is not None:
        start = Decimal(run["closing_balance"])
        checkpoint = run["statement_date"]
    else:
        start = _opening_sum(ctx, account["id"])
        checkpoint = None
    if checkpoint is None:
        totals_rows = _books_range(ctx, account["id"], checkpoint, inp.statement_date)
        books_total = sum((_signed(r) for r in totals_rows), Decimal(0))
        books_count = len(totals_rows)
    else:
        balance = _balance_on(ctx, account["id"], inp.statement_date)
        books_total = balance - start
        incremental = _books_range(ctx, account["id"], checkpoint, inp.statement_date)
        backdated = _backdated_rows(
            ctx, account["id"], checkpoint, run["created_at"], inp.statement_date)
        books_count = len(incremental) + len(backdated)
    try:
        window_end = inp.statement_date + timedelta(days=3)
    except OverflowError:
        window_end = date.max
    if checkpoint is not None:
        incremental_cands = _books_range(ctx, account["id"], checkpoint, window_end)
        backdated_cands = _backdated_rows(
            ctx, account["id"], checkpoint, run["created_at"], window_end)
        cand_rows = sorted(incremental_cands + backdated_cands,
                           key=lambda r: (r["posting_date"], r["seq"], r["line_no"]))
    else:
        cand_rows = _first_candidates(ctx, account["id"], window_end)
    cand_rows = _standing(ctx, cand_rows)
    stmt_lines = _stmt_lines(ctx, statement["id"])
    by_no = {line.line_no: line for line in stmt_lines}
    by_id = {line.id: line for line in stmt_lines}
    statement_total = sum((line.amount for line in stmt_lines), Decimal(0))
    allocated = _allocated_map(ctx, list({r["posting_id"] for r in cand_rows}))
    candidates: list[Candidate] = []
    for row in cand_rows:
        ref = f"{row['seq']}.{row['line_no']}"
        key = (row["posting_id"], row["line_no"])
        candidates.append(Candidate(
            entry_id=row["id"], ref=ref, day=row["posting_date"], amount=_signed(row),
            posting_id=row["posting_id"], line_no=row["line_no"],
            voucher=row["voucher_type"], allocated=allocated.get(key, Decimal(0))))
    by_ref = {c.ref: c for c in candidates}
    stored_links = _links_for_statement(ctx, statement["id"])
    seqs = _seq_by_posting(ctx, list({link["posting_id"] for link in stored_links}))
    kept: list[Kept] = []
    kept_keys: set[tuple[str, str, int]] = set()
    for link in stored_links:
        line = by_id.get(link["statement_line_id"])
        if line is None:
            continue
        seq = seqs.get(link["posting_id"])
        if seq is None:
            continue
        kept.append(Kept(line_no=line.line_no, stmt_amount=line.amount,
                         ref=f"{seq}.{link['books_line_no']}",
                         allocate=Decimal(link["allocated_amount"]),
                         posting_id=link["posting_id"],
                         books_line_no=link["books_line_no"],
                         statement_line_id=link["statement_line_id"]))
        kept_keys.add((link["statement_line_id"], link["posting_id"], link["books_line_no"]))
    kept.sort(key=lambda k: (k.line_no, k.ref))
    kept_sum: dict[int, Decimal] = {}
    for item in kept:
        kept_sum[item.line_no] = kept_sum.get(item.line_no, Decimal(0)) + item.allocate

    def _open(line: StmtLine) -> Decimal:
        # An unmatched line is matched against what is left of it after its kept links.
        if line.status != "unmatched":
            return line.amount
        return line.amount - _held(line.amount, kept_sum.get(line.line_no, Decimal(0)))

    pairs = list(inp.matches or [])
    for index, pair in enumerate(pairs):
        line = by_no.get(pair.line_no)
        cand = by_ref.get(pair.books_ref)
        if (line is not None and cand is not None
                and (line.id, cand.posting_id, cand.line_no) in kept_keys):
            continue
        if line is None or cand is None or _open(line) != cand.amount:
            raise Refusal(f"Line {pair.line_no} cannot be matched to books line {pair.books_ref}.",
                          "match_unknown", field=f"matches.{index}")
    unmatched_input = [line for line in stmt_lines if line.status == "unmatched"]
    unmatched_nos = {line.line_no for line in unmatched_input}
    stmt_shapes = _stmt_shapes(unmatched_input, kept_sum)
    books_shapes = [BooksLine(ref=c.ref, date=c.day.isoformat(), amount=format(c.amount, "f"),
                              posting_id=c.posting_id, line_no=c.line_no,
                              allocated=format(c.allocated, "f"))
                    for c in candidates]
    explicit: list[tuple[int, str]] = []
    for pair in pairs:
        if pair.line_no not in unmatched_nos or pair.books_ref not in by_ref:
            line = by_no.get(pair.line_no)
            cand = by_ref.get(pair.books_ref)
            if line is not None and cand is not None and (
                    line.id, cand.posting_id, cand.line_no) in kept_keys:
                continue
            if pair.line_no not in unmatched_nos:
                continue
        line = by_no[pair.line_no]
        cand = by_ref[pair.books_ref]
        if (line.id, cand.posting_id, cand.line_no) in kept_keys:
            continue
        explicit.append((pair.line_no, pair.books_ref))
    result = propose_matches(stmt_shapes, books_shapes, explicit=tuple(explicit))
    remainders: dict[int, Decimal] = {
        line.line_no: Decimal(result.remainders[line.line_no]) for line in unmatched_input}
    unmatched = [line for line in unmatched_input if remainders[line.line_no] != 0]
    unmatched.sort(key=lambda line: line.line_no)
    to_match_ids = [line.id for line in unmatched_input if remainders[line.line_no] == 0]
    difference = closing - (start + books_total)
    return ReconcilePlan(account, statement, inp.statement_date, closing, start, checkpoint,
                         books_total, books_count, statement_total, kept,
                         list(result.proposals), remainders, unmatched, to_match_ids,
                         candidates, stmt_lines, difference)


def _signed_shown(shown: str, value: Decimal) -> str:
    return f"+{shown}" if value >= 0 else shown


def _rule_proposals(ctx: Ctx, unmatched: list[StmtLine]) -> list[tuple[int, str, str, str]]:
    """Each unmatched line's rule proposal as (line number, rule name, kind,
    card value). Empty when no line meets a rule."""
    out: list[tuple[int, str, str, str]] = []
    for line in unmatched:
        found = rule_match.propose(ctx, {"amount": line.amount, "description": line.description,
                                         "line_no": line.line_no, "id": line.id})
        if not isinstance(found, dict):
            continue
        rule_name = found.get("rule")
        kind = found.get("entry_kind")
        if not isinstance(rule_name, str) or not rule_name.strip():
            continue
        if kind not in ("expense", "transfer", "payment"):
            continue
        if kind == "payment":
            party_id = found.get("party_id")
            if not isinstance(party_id, str) or not party_id:
                continue
            row = ctx.conn.execute(select(m.party.c.name).where(
                m.party.c.company_id == ctx.company_id,
                m.party.c.id == party_id)).first()
            if row is None:
                continue
            prep = "from" if line.amount >= 0 else "to"
            out.append((line.line_no, rule_name.strip(), kind,
                        f"line {line.line_no}: payment {prep} {row[0]}"))
            continue
        account_id = found.get("account_id")
        if not isinstance(account_id, str) or not account_id:
            continue
        row = ctx.conn.execute(select(m.account.c.number, m.account.c.name).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.id == account_id)).first()
        if row is None:
            continue
        out.append((line.line_no, rule_name.strip(), kind,
                    f"line {line.line_no}: {kind} to {row[0]} {row[1]}"))
    return out


def preview_reconcile_account(ctx: Ctx, inp: ReconcileAccount) -> Preview:
    plan = _plan(ctx, inp)
    sh = Shown(ctx.currency)
    if "Read_as" in plan.account:
        sh.filled("account", f"{plan.account['number']} {plan.account['name']}", "read_as",
                  plan.account["Read_as"])
    sh.line("Statement", plan.statement["name"])
    sh.line("Period", f"{plan.statement_date:%b %Y}")
    sh.line("Start", sh.amount(plan.start))
    books = _signed_shown(sh.amount(plan.books_total), plan.books_total)
    sh.line("Books total", f"{books}, {_lines_word(plan.books_count)}")
    total = _signed_shown(sh.amount(plan.statement_total), plan.statement_total)
    sh.line("Statement total", f"{total}, {_lines_word(len(plan.stmt_lines))}")
    sh.line("Closing", sh.amount(plan.closing))
    sh.line("Difference", sh.amount(plan.difference))
    by_no = {line.line_no: line for line in plan.stmt_lines}
    for proposal in plan.proposals[:CARD_CAP]:
        line = by_no[proposal.line_no]
        stmt = _signed_shown(sh.amount(line.amount), line.amount)
        alloc = sh.amount(Decimal(proposal.allocate))
        sh.line("Match", f"Line {proposal.line_no} {stmt} with books line {proposal.ref}, allocate {alloc}")
    if len(plan.proposals) > CARD_CAP:
        sh.line("Match", f"\u2026and {len(plan.proposals) - CARD_CAP} more")
    for item in plan.kept[:CARD_CAP]:
        stmt = _signed_shown(sh.amount(item.stmt_amount), item.stmt_amount)
        alloc = sh.amount(item.allocate)
        sh.line("Kept", f"Line {item.line_no} {stmt} with books line {item.ref}, allocate {alloc}")
    if len(plan.kept) > CARD_CAP:
        sh.line("Kept", f"\u2026and {len(plan.kept) - CARD_CAP} more")
    for line in plan.unmatched[:CARD_CAP]:
        stmt = _signed_shown(sh.amount(line.amount), line.amount)
        desc = f" {line.description}" if line.description else ""
        sh.line("Unmatched", f"Line {line.line_no} {stmt}{desc}: {UNMATCHED_TAIL}")
    if len(plan.unmatched) > CARD_CAP:
        sh.line("Unmatched", f"\u2026and {len(plan.unmatched) - CARD_CAP} more")
    found_rules = _rule_proposals(ctx, plan.unmatched)
    for _, rule_name, _, value in found_rules[:CARD_CAP]:
        sh.line(f"Rule {rule_name} proposes", value)
    if len(found_rules) > CARD_CAP:
        sh.line("Rule proposes", f"\u2026and {len(found_rules) - CARD_CAP} more")
    sh.book(BOOKS_LINE)
    sh.title(f"Reconcile {plan.account['number']} {plan.account['name']}")
    parts: list = [
        plan.account["id"], plan.statement["id"], plan.statement_date.isoformat(),
        plan.closing, plan.start, plan.books_total, plan.statement_total, plan.difference,
        [(k.line_no, format(k.stmt_amount, "f"), k.ref, format(k.allocate, "f")) for k in plan.kept],
        [(p.line_no, p.ref, p.allocate, p.cleared) for p in plan.proposals],
        sorted((no, format(value, "f")) for no, value in plan.remainders.items()),
        [line.line_no for line in plan.unmatched], plan.to_match_ids,
    ]
    if found_rules:
        parts.append([(no, rule, kind, value) for no, rule, kind, value in found_rules])
    return Preview(sh.card(), _token(*parts))


def read_set_reconcile_account(ctx: Ctx, inp: ReconcileAccount) -> list[tuple[str, str]]:
    plan = _plan(ctx, inp)
    link_ids = list(ctx.conn.execute(select(t.link.c.id).join(
        t.statement_line, t.statement_line.c.id == t.link.c.statement_line_id).join(
        t.statement, t.statement.c.id == t.statement_line.c.statement_id).where(
        t.statement.c.company_id == ctx.company_id,
        t.statement.c.account_id == plan.account["id"])).scalars())
    rule_ids = list(ctx.conn.execute(select(t.rule.c.id).where(
        t.rule.c.company_id == ctx.company_id)).scalars())
    return ([("company", ctx.company_id), ("account", plan.account["id"]),
             ("bank_statement", plan.statement["id"])]
            + [("bank_statement_line", line.id) for line in plan.stmt_lines]
            + [("ledger_entry", cand.entry_id) for cand in plan.candidates]
            + [("bank_line_link", lid) for lid in link_ids]
            + [("bank_rule", rid) for rid in rule_ids])


def _posted_text(number: str, name: str, day: date, closing: Decimal,
                 difference: Decimal, unmatched: int) -> str:
    text = (f"{number} {name} reconciled to {day.isoformat()}. "
            f"Closing {format(closing, 'f')}, difference {format(difference, 'f')}.")
    if unmatched == 1:
        text += " 1 line still unmatched."
    elif unmatched > 1:
        text += f" {unmatched} lines still unmatched."
    return text


def commit_reconcile_account(ctx: Ctx, inp: ReconcileAccount, key: str) -> Result:
    plan = _plan(ctx, inp)
    by_no = {line.line_no: line for line in plan.stmt_lines}
    by_ref = {c.ref: c for c in plan.candidates}
    for proposal in plan.proposals:
        line = by_no[proposal.line_no]
        cand = by_ref[proposal.ref]
        try:
            amount = to_amount(proposal.allocate, ctx.currency, allow_negative=True)
        except MoneyError as exc:
            raise Refusal(f"An amount is not valid: {exc}.", "bad_amount") from None
        ctx.conn.execute(t.link.insert().values(
            id=new_id(), company_id=ctx.company_id, statement_line_id=line.id,
            currency=ctx.currency, posting_id=cand.posting_id, books_line_no=cand.line_no,
            allocated_amount=amount,
            clearance_date=plan.statement_date if proposal.cleared else None))
    for line_id in plan.to_match_ids:
        ctx.conn.execute(t.statement_line.update().where(
            t.statement_line.c.id == line_id,
            t.statement_line.c.status == "unmatched").values(status="matched"))
    if plan.difference == 0:
        ctx.conn.execute(t.run.insert().values(
            id=new_id(), company_id=ctx.company_id, account_id=plan.account["id"],
            statement_id=plan.statement["id"], currency=ctx.currency,
            statement_date=plan.statement_date, closing_balance=plan.closing,
            difference=plan.difference, operation_key=key, created_at=now()))
        ctx.conn.execute(t.statement.update().where(
            t.statement.c.id == plan.statement["id"]).values(status="reconciled"))
    audit(ctx, "reconcile_account", "bank_statement", plan.statement["id"],
          detail={"name": plan.statement["name"], "difference": format(plan.difference, "f")})
    text = _posted_text(plan.account["number"], plan.account["name"], plan.statement_date,
                        plan.closing, plan.difference, len(plan.unmatched))
    return Result(text, {"statement": plan.statement["name"],
                         "difference": format(plan.difference, "f"),
                         "unmatched": len(plan.unmatched)})


def reconcile_account_by_key(ctx: Ctx, key: str) -> Result | None:
    import json as _json

    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    stored = _json.loads(row["result_json"])
    return Result(stored.get("text") or "", stored.get("data") or {})


RECONCILE_ACCOUNT_CONTRACT = WriteContract(
    "reconcile_account", "bank", "write",
    "Match an imported statement to the books lines on one bank account up to a statement date "
    "and closing balance. The card shows the difference and each proposed match.",
    ReconcileAccount, preview=preview_reconcile_account, commit=commit_reconcile_account,
    find_by_operation_key=reconcile_account_by_key, read_set=read_set_reconcile_account,
    moves_money=False, amounts=())


def run_explain_difference(ctx: Ctx, inp: ExplainDifference) -> Result:
    account = paying_account(ctx, inp.account, field="account")
    found = _statements_for(ctx, account["id"], inp.statement)
    if not found:
        raise Refusal(f"I can't find statement {inp.statement} for "
                      f"{account['number']} {account['name']}. Import it first?",
                      "statement_unknown", field="statement")
    statement = found[0]
    closing = _closing(ctx, inp.closing_balance)
    statement_date: date = statement["statement_date"]
    run = _latest_run(ctx, account["id"])
    if run is not None:
        start = Decimal(run["closing_balance"])
        checkpoint = run["statement_date"]
    else:
        start = _opening_sum(ctx, account["id"])
        checkpoint = None
    if checkpoint is None:
        totals_rows = _books_range(ctx, account["id"], checkpoint, statement_date)
        books_total = sum((_signed(r) for r in totals_rows), Decimal(0))
    else:
        balance = _balance_on(ctx, account["id"], statement_date)
        books_total = balance - start
    try:
        window_end = statement_date + timedelta(days=3)
    except OverflowError:
        window_end = date.max
    if checkpoint is not None:
        incremental_cands = _books_range(ctx, account["id"], checkpoint, window_end)
        backdated_cands = _backdated_rows(
            ctx, account["id"], checkpoint, run["created_at"], window_end)
        cand_rows = sorted(incremental_cands + backdated_cands,
                           key=lambda r: (r["posting_date"], r["seq"], r["line_no"]))
    else:
        cand_rows = _first_candidates(ctx, account["id"], window_end)
    cand_rows = _standing(ctx, cand_rows)
    stmt_lines = _stmt_lines(ctx, statement["id"])
    statement_total = sum((line.amount for line in stmt_lines), Decimal(0))
    allocated = _allocated_map(ctx, list({r["posting_id"] for r in cand_rows}))
    candidates: list[Candidate] = []
    for row in cand_rows:
        ref = f"{row['seq']}.{row['line_no']}"
        key = (row["posting_id"], row["line_no"])
        candidates.append(Candidate(
            entry_id=row["id"], ref=ref, day=row["posting_date"], amount=_signed(row),
            posting_id=row["posting_id"], line_no=row["line_no"],
            voucher=row["voucher_type"], allocated=allocated.get(key, Decimal(0))))
    unmatched_input = [line for line in stmt_lines if line.status == "unmatched"]
    stored_links = _links_for_statement(ctx, statement["id"])
    by_id = {line.id: line for line in stmt_lines}
    kept_sum: dict[int, Decimal] = {}
    for link in stored_links:
        line = by_id.get(link["statement_line_id"])
        if line is None:
            continue
        kept_sum[line.line_no] = kept_sum.get(line.line_no, Decimal(0)) + Decimal(link["allocated_amount"])
    stmt_shapes = _stmt_shapes(unmatched_input, kept_sum)
    books_shapes = [BooksLine(ref=c.ref, date=c.day.isoformat(), amount=format(c.amount, "f"),
                              posting_id=c.posting_id, line_no=c.line_no,
                              allocated=format(c.allocated, "f"))
                    for c in candidates]
    result = propose_matches(stmt_shapes, books_shapes)
    unmatched: list[StmtLine] = []
    for line in unmatched_input:
        if Decimal(result.remainders[line.line_no]) != 0:
            unmatched.append(line)
    unmatched.sort(key=lambda line: line.line_no)
    difference = closing - (start + books_total)
    sh = Shown(ctx.currency)
    start_shown = sh.amount(start, "value", "start")
    books_shown = sh.amount(books_total, "value", "books_total")
    stmt_shown = sh.amount(statement_total, "value", "statement_total")
    closing_shown = sh.amount(closing, "value", "closing")
    diff_shown = sh.amount(difference, "value", "difference")
    text = (f"{account['number']} {account['name']} against {statement['name']}. "
            f"Start {start_shown}, books total {books_shown}, statement total {stmt_shown}, "
            f"closing {closing_shown}, difference {diff_shown}.")
    if unmatched:
        parts = []
        for line in unmatched:
            desc = f" {line.description}" if line.description else ""
            parts.append(f"line {line.line_no} {format(line.amount, 'f')}{desc}")
        text += "\nUnmatched: " + ", ".join(parts) + "."
    ordered = sorted(candidates, key=lambda c: (c.day, c.ref))[:50]
    data = {"start": format(start, "f"), "books_total": format(books_total, "f"),
            "statement_total": format(statement_total, "f"), "closing": format(closing, "f"),
            "difference": format(difference, "f"),
            "unmatched": [{"line_no": line.line_no, "date": line.day.isoformat(),
                           "amount": format(line.amount, "f"), "description": line.description}
                          for line in unmatched],
            "candidates": [{"ref": c.ref, "date": c.day.isoformat(),
                            "amount": format(c.amount, "f"), "voucher": c.voucher}
                           for c in ordered]}
    figures = [start_shown, books_shown, stmt_shown, closing_shown, diff_shown]
    return Result(text, data, figures, sh.amounts)


EXPLAIN_DIFFERENCE_CONTRACT = Contract(
    "explain_difference", "bank", "read",
    "Explain the difference between a statement and the books lines on one bank account, "
    "with the start, totals, closing and unmatched lines.",
    ExplainDifference, run=run_explain_difference, amounts=("value",))
