"""The proof that a move ties: each account against its source row.

Every balance is read as of the first day of the books, so entries posted
later never change the answer. The source figures come from the one balances
file; the open-item and stock ties come from the files and the hand position.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import Contract, Input, Result, Shown
from erpclaw_core.money import quantize, to_decimal
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.receivable_tables import customer_opening_receivable
from erpclaw_core.setup import books_start

from .batches import find_batch
from .tables import batch, batch_row

ZERO = Decimal("0")


class MoveinVerify(Input):
    pass


@dataclass
class ProofRow:
    account_id: str
    number: str
    name: str
    source: Decimal
    books: Decimal
    diff: Decimal


@dataclass
class Proof:
    start: date
    batches: int
    source_debit: Decimal | None
    source_credit: Decimal | None
    books_debit: Decimal
    books_credit: Decimal
    clearing: Decimal
    clearing_number: str
    clearing_name: str
    open_invoices: Decimal
    receivables: Decimal
    open_bills: Decimal
    payables: Decimal
    stock_source: Decimal | None
    stock_books: Decimal
    rows: list[ProofRow] = field(default_factory=list)
    matches: bool = False
    failures: list[str] = field(default_factory=list)


def _role_balance(ctx: Ctx, role: str, start: date) -> Decimal:
    total = ZERO
    ids = ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.account_type == role,
        m.account.c.is_group.is_(False))).scalars().all()
    for account_id in ids:
        total += ledger.balance(ctx, account_id, start)
    return total


def _text(value) -> Decimal:
    return to_decimal(value) if value is not None else ZERO


def compute_proof(ctx: Ctx) -> Proof:
    """Every figure of the proof, from the books as of their first day."""
    start = books_start(ctx)
    batches = [dict(r) for r in ctx.conn.execute(select(batch).where(
        batch.c.company_id == ctx.company_id, batch.c.state == "committed")
        .order_by(batch.c.number)).mappings()]
    # At most one balances batch is ever committed: a second balances file refuses.
    source = find_batch(ctx, "balances")

    rows: list[ProofRow] = []
    folded = ZERO
    stock_source: Decimal | None = None
    if source is not None:
        stored = [dict(r) for r in ctx.conn.execute(select(batch_row).where(
            batch_row.c.batch_id == source["id"]).order_by(batch_row.c.row_no)).mappings()]
        accounts = {a["id"]: a for a in ctx.conn.execute(select(m.account).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.id.in_({r["account_id"] for r in stored if r["account_id"]}))).mappings()}
        stock = ZERO
        equity_rows: list[dict] = []
        for stored_row in stored:
            account = accounts[stored_row["account_id"]]
            signed = _text(stored_row["debit"]) - _text(stored_row["credit"])
            if stored_row["row_role"] == "equity":
                equity_rows.append(stored_row)
                folded += signed
                continue
            if stored_row["row_role"] == "check" and account["account_type"] == "stock":
                stock += signed
            books = ledger.balance(ctx, account["id"], start)
            rows.append(ProofRow(account["id"], account["number"], account["name"],
                                 signed, books, books - signed))
        stock_source = stock
        if equity_rows:
            equity = ledger.account_by_type(ctx, "opening_balance")
            own = next((r for r in rows if r.account_id == equity["id"]), None)
            if own is None:
                books = ledger.balance(ctx, equity["id"], start)
                rows.append(ProofRow(equity["id"], equity["number"], equity["name"],
                                     folded, books, books - folded))
            else:
                own.source += folded
                own.diff = own.books - own.source

    clearing_account = ledger.account_by_type(ctx, "opening_clearing")
    clearing = ledger.balance(ctx, clearing_account["id"], start)
    books_debit, books_credit = ZERO, ZERO
    for account_id in ctx.conn.execute(select(m.account.c.id).where(
            m.account.c.company_id == ctx.company_id,
            m.account.c.is_group.is_(False))).scalars():
        balance = ledger.balance(ctx, account_id, start)
        if balance > 0:
            books_debit += balance
        elif balance < 0:
            books_credit -= balance
    hand_customers = sum((_text(v) for v in ctx.conn.execute(select(
        customer_opening_receivable.c.amount).where(
        customer_opening_receivable.c.company_id == ctx.company_id)).scalars()), ZERO)
    hand_suppliers = sum((_text(v) for v in ctx.conn.execute(select(
        supplier_payable.c.amount).where(
        supplier_payable.c.company_id == ctx.company_id,
        supplier_payable.c.source_type == "opening")).scalars()), ZERO)
    open_invoices = sum((_text(b["total"]) for b in batches if b["kind"] == "open_invoices"),
                        ZERO) + hand_customers
    open_bills = sum((_text(b["total"]) for b in batches if b["kind"] == "open_bills"),
                     ZERO) + hand_suppliers
    receivables = _role_balance(ctx, "receivable", start)
    payables = -_role_balance(ctx, "payable", start)
    stock_books = _role_balance(ctx, "stock", start)

    failures: list[str] = []
    if clearing != 0:
        failures.append("clearing")
    if open_invoices != receivables:
        failures.append("invoices")
    if open_bills != payables:
        failures.append("bills")
    if stock_source is not None and stock_source != stock_books:
        failures.append("stock")
    if source is not None and (_text(source["debit"]) != books_debit
                               or _text(source["credit"]) != books_credit):
        failures.append("totals")
    for proof_row in rows:
        if proof_row.diff != 0:
            failures.append(f"account:{proof_row.number}")
    return Proof(
        start=start, batches=len(batches),
        source_debit=_text(source["debit"]) if source is not None else None,
        source_credit=_text(source["credit"]) if source is not None else None,
        books_debit=books_debit, books_credit=books_credit,
        clearing=clearing, clearing_number=clearing_account["number"],
        clearing_name=clearing_account["name"], open_invoices=open_invoices,
        receivables=receivables, open_bills=open_bills, payables=payables,
        stock_source=stock_source, stock_books=stock_books, rows=rows,
        matches=not failures, failures=failures)


def _failing_sentence(proof: Proof, failure: str) -> str:
    if failure == "clearing":
        return f"{proof.clearing_number} {proof.clearing_name} is not at zero."
    if failure == "invoices":
        return "The open invoices do not equal the receivables."
    if failure == "bills":
        return "The open bills do not equal the payables."
    if failure == "stock":
        return "The stock does not equal the stock rows."
    if failure == "totals":
        return "The source totals do not equal the books totals."
    number = failure.partition(":")[2]
    name = next(r.name for r in proof.rows if r.number == number)
    return f"{number} {name} differs from the source."


def render_proof(proof: Proof, currency: str) -> Result:
    """The proof as an answer: the verdict first, then every figure in the amounts' order."""
    sh = Shown(currency)
    figures: list[str] = []
    parts: list[str] = []
    if proof.matches:
        zero = format(quantize(ZERO, currency), "f")
        parts.append("The balance of each account equals the source's, the open items equal the "
                     "receivable and the payable, the stock equals the stock rows, and "
                     f"{proof.clearing_number} {proof.clearing_name} is at {zero}.")
    else:
        parts.extend(_failing_sentence(proof, failure) for failure in proof.failures)
    if proof.source_debit is not None and proof.source_credit is not None:
        shown_debit = sh.amount(proof.source_debit, "source_debit")
        shown_credit = sh.amount(proof.source_credit, "source_credit")
        shown_books_debit = sh.amount(proof.books_debit, "books_debit")
        shown_books_credit = sh.amount(proof.books_credit, "books_credit")
        figures += [shown_debit, shown_credit, shown_books_debit, shown_books_credit]
        parts.append(f"The source file totals {shown_debit} debit and {shown_credit} credit; "
                     f"the books total {shown_books_debit} debit and {shown_books_credit} credit.")
    else:
        shown_books_debit = sh.amount(proof.books_debit, "books_debit")
        shown_books_credit = sh.amount(proof.books_credit, "books_credit")
        figures += [shown_books_debit, shown_books_credit]
        parts.append(f"The books total {shown_books_debit} debit and {shown_books_credit} credit, "
                     "with no balances file to compare.")
    shown_clearing = sh.amount(proof.clearing, "clearing", proof.clearing_number)
    figures.append(shown_clearing)
    parts.append(f"{proof.clearing_number} {proof.clearing_name} is at {shown_clearing}.")
    shown_invoices = sh.amount(proof.open_invoices, "open_invoices")
    shown_receivables = sh.amount(proof.receivables, "receivables")
    shown_bills = sh.amount(proof.open_bills, "open_bills")
    shown_payables = sh.amount(proof.payables, "payables")
    figures += [shown_invoices, shown_receivables, shown_bills, shown_payables]
    parts.append(f"Open invoices total {shown_invoices} against receivables of {shown_receivables}; "
                 f"open bills total {shown_bills} against payables of {shown_payables}.")
    if proof.stock_source is not None:
        shown_stock_source = sh.amount(proof.stock_source, "stock_source")
        shown_stock_books = sh.amount(proof.stock_books, "stock_books")
        figures += [shown_stock_source, shown_stock_books]
        parts.append(f"The stock rows total {shown_stock_source} against stock of {shown_stock_books}.")
    else:
        shown_stock_books = sh.amount(proof.stock_books, "stock_books")
        figures.append(shown_stock_books)
        parts.append(f"Stock in the books is {shown_stock_books}; no balances file gives the stock rows.")
    for proof_row in proof.rows:
        shown_source = sh.amount(proof_row.source, "source", proof_row.number)
        shown_books = sh.amount(proof_row.books, "books", proof_row.number)
        figures += [shown_source, shown_books]
        parts.append(f"{proof_row.number} {proof_row.name}: source {shown_source}, books {shown_books}.")
    parts.append("This holds for a move on the first day of a year.")

    def text(value: Decimal | None) -> str | None:
        return format(quantize(value, currency), "f") if value is not None else None

    data = {"batches": proof.batches, "source_debit": text(proof.source_debit),
            "source_credit": text(proof.source_credit), "books_debit": text(proof.books_debit),
            "books_credit": text(proof.books_credit), "clearing": text(proof.clearing),
            "open_invoices": text(proof.open_invoices), "receivables": text(proof.receivables),
            "open_bills": text(proof.open_bills), "payables": text(proof.payables),
            "stock_source": text(proof.stock_source), "stock_books": text(proof.stock_books),
            "matches": proof.matches,
            "accounts": [{"account": r.number, "source": text(r.source), "books": text(r.books),
                          "diff": text(r.diff)} for r in proof.rows]}
    return Result(" ".join(parts), data, figures, sh.amounts)


def run_verify(ctx: Ctx, inp: MoveinVerify) -> Result:
    return render_proof(compute_proof(ctx), ctx.currency)


CONTRACT = Contract(
    "movein_verify", "move_in", "read",
    "Prove the move ties: each account's balance as of the books' start against the balances file, "
    "the open invoices and bills against the receivable and the payable, the stock against the stock "
    "rows, and the clearing account. Reads only; answers at once.",
    MoveinVerify, run=run_verify,
    amounts=("source_debit", "source_credit", "books_debit", "books_credit", "clearing",
             "open_invoices", "receivables", "open_bills", "payables", "stock_source",
             "stock_books", "source", "books"))
CONTRACTS = [CONTRACT]
DECLARES = {
    "tool_areas": {"movein_verify": {"area": "move_in", "place": 90}},
    "uses": [],
    "approval_amounts": [],
    "rights": {},
}
