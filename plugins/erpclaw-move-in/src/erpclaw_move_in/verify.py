"""The proof that a move ties: each account against its source row.

Every balance is the balance that the move gave the account: the postings of
the move itself (opening, opening stock, old open items and the sign-off), by
their kind, with their undos, on any day. Other entries never change the
answer. The source figures come from the one balances file; the open-item and
stock ties come from the files and the hand position.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import and_, or_, select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Contract, Input, Result, Shown
from erpclaw_core.money import quantize, to_decimal
from erpclaw_core.payable_tables import supplier_payable
from erpclaw_core.receivable_tables import customer_opening_receivable
from erpclaw_core.setup import books_start

from .batches import find_batch, signed_off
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
    kind: str = ""


@dataclass
class Ahead:
    """What the sign-off will leave of the failures, worked out from the proof alone: the failures that stay
    after it (the codes of `Proof.failures`, in their order), the difference of each account row that stays,
    and whether the amount that 1910 holds is exactly what the open items and the stock make. `hand` holds the
    accounts whose staying difference is exactly what deliveries and bills entered by hand hold (account number,
    the amount without a sign); `rest` is what stays and is not explained by them."""
    staying: list[str]
    diffs: dict[str, Decimal]
    explained: bool
    hand: dict[str, Decimal] = field(default_factory=dict)
    rest: list[str] = field(default_factory=list)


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
    source_net_debit: Decimal | None = None
    source_net_credit: Decimal | None = None
    equity_by_hand: Decimal = ZERO
    equity_number: str = ""
    equity_name: str = ""
    undone_invoices: Decimal = ZERO
    undone_bills: Decimal = ZERO
    net: dict[str, Decimal] = field(default_factory=dict)
    # Per account that does not agree: what deliveries and bills entered by hand hold on it, when that is all
    # the difference (account number, debit less credit).
    by_hand: list[tuple[str, Decimal]] = field(default_factory=list)
    # Hand entries on an account that differs by another amount: only its row names them.
    hand_part: dict[str, Decimal] = field(default_factory=dict)
    # Set only before the sign-off, while the clearing account holds a balance.
    ahead: Ahead | None = None
    # True once the move is signed off.
    signed: bool = False


ALWAYS = (ledger.OPENING, ledger.STOCK_OPENING)
WITH_CLEARING = ("sales_invoice", "supplier_bill", "journal")
REVERSAL = ":reversal"


@dataclass
class MovePosting:
    """One posting of the move: its kind, whether it is an undo, and its net per account."""
    kind: str
    undo: bool
    voucher_id: str
    lines: dict[str, Decimal]


def _account_ids(ctx: Ctx, role: str) -> list[str]:
    return list(ctx.conn.execute(select(m.account.c.id).where(
        m.account.c.company_id == ctx.company_id, m.account.c.account_type == role,
        m.account.c.is_group.is_(False))).scalars().all())


def _with_clearing(ctx: Ctx, clearing_ids: list[str]):
    """The ids of the postings that have a line on the clearing account."""
    le = m.ledger_entry
    return select(le.c.posting_id).where(le.c.company_id == ctx.company_id,
                                         le.c.account_id.in_(clearing_ids))


def move_postings(ctx: Ctx) -> list[MovePosting]:
    """The postings of the move itself, by their kind, with their undos, on any day.

    Opening and opening stock always count. An invoice, a bill and a journal count when the posting has a line
    on the clearing account: a sale never has one, and the undo of a posting has the same accounts as the
    posting. No day and no time decides."""
    p, le = m.posting, m.ledger_entry
    kinds = list(ALWAYS) + [k + REVERSAL for k in ALWAYS]
    with_clearing = list(WITH_CLEARING) + [k + REVERSAL for k in WITH_CLEARING]
    clearing_ids = _account_ids(ctx, "opening_clearing")
    counts = p.c.voucher_type.in_(kinds)
    if clearing_ids:
        counts = or_(counts, and_(p.c.voucher_type.in_(with_clearing),
                                  p.c.id.in_(_with_clearing(ctx, clearing_ids))))
    rows = ctx.conn.execute(select(
        p.c.id, p.c.voucher_type, p.c.voucher_id, le.c.account_id, le.c.functional_debit,
        le.c.functional_credit).join(le, le.c.posting_id == p.c.id).where(
        p.c.company_id == ctx.company_id, le.c.company_id == ctx.company_id, counts)
        .order_by(p.c.id)).all()
    found: dict[str, MovePosting] = {}
    for row in rows:
        undo = row.voucher_type.endswith(REVERSAL)
        entry = found.setdefault(row.id, MovePosting(
            row.voucher_type.removesuffix(REVERSAL), undo, row.voucher_id, {}))
        entry.lines[row.account_id] = (entry.lines.get(row.account_id, ZERO)
                                       + row.functional_debit - row.functional_credit)
    return list(found.values())


def _held(ctx: Ctx, account_ids: list[str]) -> Decimal:
    """All that the accounts hold today, of any kind and on any day."""
    if not account_ids:
        return ZERO
    le = m.ledger_entry
    rows = ctx.conn.execute(select(le.c.functional_debit, le.c.functional_credit).where(
        le.c.company_id == ctx.company_id, le.c.account_id.in_(account_ids))).all()
    return sum((r.functional_debit - r.functional_credit for r in rows), ZERO)


def clearing_held(ctx: Ctx, account_id: str) -> Decimal:
    """What the clearing account holds: the sign-off moves all of it."""
    return _held(ctx, [account_id])


def _by_hand(ctx: Ctx, equity_ids: list[str], clearing_ids: list[str]) -> Decimal:
    """Debit less credit on the equity account from entries by hand: a journal and its undo without a line
    on the clearing account."""
    if not equity_ids:
        return ZERO
    p, le = m.posting, m.ledger_entry
    kinds = ["journal", "journal" + REVERSAL]
    where = [p.c.company_id == ctx.company_id, le.c.company_id == ctx.company_id,
             p.c.voucher_type.in_(kinds), le.c.account_id.in_(equity_ids)]
    if clearing_ids:
        where.append(p.c.id.notin_(_with_clearing(ctx, clearing_ids)))
    rows = ctx.conn.execute(select(le.c.functional_debit, le.c.functional_credit).join(
        p, le.c.posting_id == p.c.id).where(*where)).all()
    return sum((r.functional_debit - r.functional_credit for r in rows), ZERO)


# The kinds that an owner posts by hand and that are a delivery or a bill: a receipt against an order, a delivery
# from record_goods_received (it posts under its own kind), and a supplier bill. Not in the list, on purpose:
# a count, a write-off, a move between warehouses and an opening change the quantity or the start, they are not a
# delivery or a bill; a return to a supplier, a credit note and a supplier payment only lower what a delivery or a
# bill raised, and the sentence names deliveries and bills. An account that only these hold stays unexplained, so
# the check names nothing rather than a wrong kind.
HAND_KINDS = ("purchase_receipt", "stock_goods_received", "supplier_bill")


def _hand_documents(ctx: Ctx, account_ids: list[str], clearing_ids: list[str]) -> dict[str, Decimal]:
    """Debit less credit on each of the accounts from deliveries and bills entered by hand, with their undos: the
    postings of those kinds that the move does not hold, which have no line on the clearing account. One read for
    all the accounts; an account with none is not in the answer."""
    if not account_ids:
        return {}
    p, le = m.posting, m.ledger_entry
    kinds = list(HAND_KINDS) + [k + REVERSAL for k in HAND_KINDS]
    where = [p.c.company_id == ctx.company_id, le.c.company_id == ctx.company_id,
             p.c.voucher_type.in_(kinds), le.c.account_id.in_(account_ids)]
    if clearing_ids:
        where.append(p.c.id.notin_(_with_clearing(ctx, clearing_ids)))
    held: dict[str, Decimal] = {}
    for r in ctx.conn.execute(select(le.c.account_id, le.c.functional_debit, le.c.functional_credit).join(
            p, le.c.posting_id == p.c.id).where(*where)).all():
        held[r.account_id] = held.get(r.account_id, ZERO) + r.functional_debit - r.functional_credit
    return held


def _role_balance(ctx: Ctx, role: str, net: dict[str, Decimal]) -> Decimal:
    """Debit less credit on the accounts of a role, from the postings of the move."""
    return sum((net.get(account_id, ZERO) for account_id in _account_ids(ctx, role)), ZERO)


def _undone(ctx: Ctx, postings: list[MovePosting], kind: str, role: str) -> Decimal:
    """What the undone old items of one kind come to: the lines of their undos on the accounts of a role."""
    ids = set(_account_ids(ctx, role))
    return abs(sum((v for post in postings if post.undo and post.kind == kind
                    for account_id, v in post.lines.items() if account_id in ids), ZERO))


def sides(amounts) -> tuple[Decimal, Decimal]:
    debit, credit = ZERO, ZERO
    for amount in amounts:
        if amount > 0:
            debit += amount
        elif amount < 0:
            credit -= amount
    return debit, credit


def after_sign_off(proof: Proof, clearing_id: str, equity_id: str) -> tuple[Decimal, Decimal, Decimal]:
    """The books totals and the equity balance once the sign-off journal posts: the postings of the move, with
    the clearing account empty and its amount on the equity account."""
    net = dict(proof.net)
    new_equity = net.get(equity_id, ZERO) + proof.clearing
    net[clearing_id] = ZERO
    net[equity_id] = new_equity
    books_debit, books_credit = sides(net.values())
    return books_debit, books_credit, new_equity


def _ahead(proof: Proof, clearing_id: str, equity_id: str) -> Ahead:
    """The failures that the sign-off does not clear. The same tests as the warnings of the sign-off card: the
    open items and the stock do not move, the totals and the account rows are read after the journal."""
    books_debit, books_credit, new_equity = after_sign_off(proof, clearing_id, equity_id)
    staying: list[str] = []
    diffs: dict[str, Decimal] = {}
    if proof.open_invoices - proof.undone_invoices != proof.receivables:
        staying.append("invoices")
    if proof.open_bills - proof.undone_bills != proof.payables:
        staying.append("bills")
    if proof.stock_source is not None and proof.stock_source != proof.stock_books:
        staying.append("stock")
    if (proof.source_net_debit is not None and proof.source_net_credit is not None
            and (proof.source_net_debit != books_debit or proof.source_net_credit != books_credit)):
        staying.append("totals")
    for proof_row in proof.rows:
        if proof_row.account_id == clearing_id:
            books = ZERO
        elif proof_row.account_id == equity_id:
            books = new_equity
        else:
            books = proof_row.books
        if books != proof_row.source:
            staying.append(f"account:{proof_row.number}")
            diffs[proof_row.number] = books - proof_row.source
    explained = -proof.clearing == proof.open_invoices + proof.stock_books - proof.open_bills
    hand = _hand_accounts(proof, staying, diffs)
    return Ahead(staying, diffs, explained, hand,
                 _not_by_hand(proof, staying, diffs, hand, books_debit, books_credit, new_equity))


def _hand_accounts(proof: Proof, staying: list[str], diffs: dict[str, Decimal]) -> dict[str, Decimal]:
    """The accounts that stay different after the sign-off by exactly what deliveries and bills entered by hand
    hold on them (the amount without a sign)."""
    by_hand = dict(proof.by_hand)
    found: dict[str, Decimal] = {}
    for failure in staying:
        number = failure.partition(":")[2]
        if (failure.startswith("account:") and number != proof.equity_number and number in by_hand
                and abs(diffs[number]) == abs(by_hand[number])):
            found[number] = abs(by_hand[number])
    return found


def _not_by_hand(proof: Proof, staying: list[str], diffs: dict[str, Decimal], hand: dict[str, Decimal],
                 books_debit: Decimal, books_credit: Decimal, new_equity: Decimal) -> list[str]:
    """What stays after the sign-off and is not a hand entry: the account rows that are not, the stock when its
    difference is only the stock accounts that are, and the totals when they are equal without the hand entries."""
    kinds = {r.number: r.kind for r in proof.rows}
    hand_stock = sum((diffs[n] for n in hand if kinds.get(n) == "stock"), ZERO)
    rest: list[str] = []
    for failure in staying:
        number = failure.partition(":")[2]
        if failure.startswith("account:") and number in hand:
            continue
        if failure == "stock" and hand_stock != 0 and proof.stock_books - proof.stock_source == hand_stock:
            continue
        if failure == "totals" and hand:
            without = [r.source + diffs[r.number] if r.number in hand else r.source for r in proof.rows]
            if sides(without) == (books_debit, books_credit):
                continue
        rest.append(failure)
    return rest


def _text(value) -> Decimal:
    return to_decimal(value) if value is not None else ZERO


def compute_proof(ctx: Ctx) -> Proof:
    """Every figure of the proof, from the postings of the move itself."""
    start = books_start(ctx)
    batches = [dict(r) for r in ctx.conn.execute(select(batch).where(
        batch.c.company_id == ctx.company_id, batch.c.state == "committed")
        .order_by(batch.c.number)).mappings()]
    # At most one balances batch is ever committed: a second balances file refuses.
    source = find_batch(ctx, "balances")

    postings = move_postings(ctx)
    clearing_ids = _account_ids(ctx, "opening_clearing")
    net: dict[str, Decimal] = {}
    for posting in postings:
        for account_id, value in posting.lines.items():
            net[account_id] = net.get(account_id, ZERO) + value
    clearing_account = ledger.account_by_type(ctx, "opening_clearing")
    # The clearing account is read whole: money that came on it by any kind of entry is not tied yet.
    for account_id in clearing_ids:
        net[account_id] = _held(ctx, [account_id])
    clearing = net.get(clearing_account["id"], ZERO)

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
            books = net.get(account["id"], ZERO)
            rows.append(ProofRow(account["id"], account["number"], account["name"],
                                 signed, books, books - signed, account["account_type"]))
        stock_source = stock
        if equity_rows:
            equity = ledger.account_by_type(ctx, "opening_balance")
            own = next((r for r in rows if r.account_id == equity["id"]), None)
            if own is None:
                books = net.get(equity["id"], ZERO)
                rows.append(ProofRow(equity["id"], equity["number"], equity["name"],
                                     folded, books, books - folded, "opening_balance"))
            else:
                own.source += folded
                own.diff = own.books - own.source

    books_debit, books_credit = sides(net.values())
    source_net_debit, source_net_credit = None, None
    if source is not None:
        source_net_debit, source_net_credit = sides(r.source for r in rows)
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
    undone_invoices = _undone(ctx, postings, "sales_invoice", "receivable")
    undone_bills = _undone(ctx, postings, "supplier_bill", "payable")
    receivables = _role_balance(ctx, "receivable", net)
    payables = -_role_balance(ctx, "payable", net)
    stock_books = _role_balance(ctx, "stock", net)
    equity_ids = _account_ids(ctx, "opening_balance")
    equity_by_hand = -_by_hand(ctx, equity_ids, clearing_ids)
    try:
        equity_account = ledger.account_by_type(ctx, "opening_balance")
    except Refusal:
        equity_account = {"number": "", "name": ""}

    failures: list[str] = []
    if clearing != 0:
        failures.append("clearing")
    if open_invoices - undone_invoices != receivables:
        failures.append("invoices")
    if open_bills - undone_bills != payables:
        failures.append("bills")
    if stock_source is not None and stock_source != stock_books:
        failures.append("stock")
    if source is not None and (source_net_debit != books_debit or source_net_credit != books_credit):
        failures.append("totals")
    by_hand: list[tuple[str, Decimal]] = []
    hand_part: dict[str, Decimal] = {}
    signed = signed_off(ctx) is not None
    looked_at = [r.account_id for r in rows if r.diff != 0 or not (signed or r.number == equity_account["number"])]
    hand_held = _hand_documents(ctx, looked_at, clearing_ids)
    for proof_row in rows:
        if proof_row.diff != 0:
            failures.append(f"account:{proof_row.number}")
        if proof_row.diff == 0 and (signed or proof_row.number == equity_account["number"]):
            continue
        held = hand_held.get(proof_row.account_id, ZERO)
        # Before the sign-off every account of the file is looked at, also one that ties; a difference is named
        # only when the hand entries are all of it.
        if held != 0 and (proof_row.diff == 0 or held == -proof_row.diff):
            by_hand.append((proof_row.number, held))
        elif held != 0 and proof_row.number != equity_account["number"]:
            hand_part[proof_row.number] = held
    proof = Proof(
        start=start, batches=len(batches),
        source_debit=_text(source["debit"]) if source is not None else None,
        source_credit=_text(source["credit"]) if source is not None else None,
        books_debit=books_debit, books_credit=books_credit,
        clearing=clearing, clearing_number=clearing_account["number"],
        clearing_name=clearing_account["name"], open_invoices=open_invoices,
        receivables=receivables, open_bills=open_bills, payables=payables,
        stock_source=stock_source, stock_books=stock_books, rows=rows,
        matches=source is not None and not failures, failures=failures,
        source_net_debit=source_net_debit, source_net_credit=source_net_credit,
        equity_by_hand=equity_by_hand, equity_number=equity_account["number"],
        equity_name=equity_account["name"], undone_invoices=undone_invoices,
        undone_bills=undone_bills, net=net, by_hand=by_hand, hand_part=hand_part, signed=signed)
    if clearing != 0 and equity_account.get("id") is not None and not signed:
        proof.ahead = _ahead(proof, clearing_account["id"], equity_account["id"])
        # The sign-off clears 1910, so what stays after it decides, and only with a list to compare.
        proof.matches = source is not None and not proof.ahead.staying
    return proof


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


NOT_IN_YET = ("The list of all balances from the old books is not in yet, so the move cannot be compared as "
              "a whole. import_movein_balances brings it in.")
NOT_COMPARED = "No list of all balances was compared."


def _made_of(sh: Shown, proof: Proof) -> str | None:
    """What 1910 is made of: only the parts that are not zero. None when no part is (1910 is then zero)."""
    text = "That is"
    shown = False
    if proof.open_invoices != 0:
        text += f" open invoices of {sh.amount(proof.open_invoices, 'open_invoices')}"
        shown = True
    if proof.stock_books != 0:
        text += f"{' plus' if shown else ''} stock of {sh.amount(proof.stock_books, 'stock_books')}"
        shown = True
    if proof.open_bills != 0:
        text += f"{' less' if shown else ''} open bills of {sh.amount(proof.open_bills, 'open_bills')}"
        shown = True
    return text + "." if shown else None


def _and_list(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _ahead_parts(sh: Shown, proof: Proof, parts: list[str]) -> None:
    """The verdict before the sign-off. 1910 always holds a balance until then, so only the failures that the
    sign-off leaves are named first; the clearing is said in its own sentence. The figures of these sentences
    come first in the list, in the order of the text."""
    ahead = proof.ahead
    clearing = f"{proof.clearing_number} {proof.clearing_name}"
    if not ahead.staying:
        shown_clearing = sh.amount(abs(proof.clearing), "clearing", proof.clearing_number)
        side = " debit" if proof.clearing > 0 else ""
        lead = "Everything matches. " if proof.matches else ""
        parts.append(f"{lead}{clearing} holds {shown_clearing}{side}, and the sign-off clears it.")
        if ahead.explained:
            made_of = _made_of(sh, proof)
            if made_of is not None:
                parts.append(made_of)
        return
    if not ahead.rest:
        named = [f"{sh.amount(amount, 'by_hand', number)} on {number} "
                 f"{next(r.name for r in proof.rows if r.number == number)}"
                 for number, amount in ahead.hand.items()]
        parts.append(f"The move ties, except what you entered by hand: {_and_list(named)}. "
                     "Import nothing more for them.")
    else:
        for failure in ahead.staying:
            number = failure.partition(":")[2]
            if failure.startswith("account:") and number in ahead.hand:
                name = next(r.name for r in proof.rows if r.number == number)
                shown_hand = sh.amount(ahead.hand[number], "by_hand", number)
                parts.append(f"{number} {name} differs from the source by {shown_hand}: "
                             "that is what you entered by hand.")
            else:
                parts.append(_failing_sentence(proof, failure))
    shown_clearing = sh.amount(abs(proof.clearing), "clearing", proof.clearing_number)
    parts.append(f"The sign-off clears {clearing}, {shown_clearing} now.")


def _ready(proof: Proof) -> bool:
    """Whether the sign-off has nothing to wait for: the list was compared, and what stays after the sign-off is
    only what was entered by hand. After the sign-off: nothing fails."""
    if proof.ahead is not None:
        return proof.source_debit is not None and not proof.ahead.rest
    return proof.matches or (proof.signed and not proof.failures)


def render_proof(proof: Proof, currency: str) -> Result:
    """The proof as an answer: the verdict first, then every figure in the amounts' order."""
    sh = Shown(currency)
    figures: list[str] = []
    parts: list[str] = []
    listed = proof.source_debit is not None
    zero = format(quantize(ZERO, currency), "f")
    if proof.ahead is not None:
        if not listed:
            parts.append(NOT_IN_YET)
        _ahead_parts(sh, proof, parts)
    elif not listed and not proof.signed:
        parts.append(NOT_IN_YET)
        parts.extend(_failing_sentence(proof, failure) for failure in proof.failures)
    elif not listed:
        if proof.failures:
            parts.extend(_failing_sentence(proof, failure) for failure in proof.failures)
        else:
            parts.append("The open items equal the receivable and the payable, the stock equals the stock "
                         f"rows, and {proof.clearing_number} {proof.clearing_name} is at {zero}.")
        parts.append(NOT_COMPARED)
    elif proof.matches:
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
        if proof.source_net_debit is not None and proof.source_net_credit is not None:
            shown_net_debit = sh.amount(proof.source_net_debit, "source_net_debit")
            shown_net_credit = sh.amount(proof.source_net_credit, "source_net_credit")
            figures += [shown_net_debit, shown_net_credit]
            parts.append(f"With the sales and costs of the file in {proof.equity_number}, the file totals "
                         f"{shown_net_debit} debit and {shown_net_credit} credit.")
    else:
        shown_books_debit = sh.amount(proof.books_debit, "books_debit")
        shown_books_credit = sh.amount(proof.books_credit, "books_credit")
        figures += [shown_books_debit, shown_books_credit]
        parts.append(f"The books total {shown_books_debit} debit and {shown_books_credit} credit.")
    shown_clearing = sh.amount(proof.clearing, "clearing", proof.clearing_number)
    figures.append(shown_clearing)
    parts.append(f"{proof.clearing_number} {proof.clearing_name} is at {shown_clearing}.")
    shown_invoices = sh.amount(proof.open_invoices, "open_invoices")
    figures.append(shown_invoices)
    invoices_text = f"Open invoices total {shown_invoices}"
    if proof.undone_invoices != 0:
        shown_undone_invoices = sh.amount(proof.undone_invoices, "undone_invoices")
        figures.append(shown_undone_invoices)
        invoices_text += f", less {shown_undone_invoices} undone,"
    shown_receivables = sh.amount(proof.receivables, "receivables")
    figures.append(shown_receivables)
    invoices_text += f" against receivables of {shown_receivables}"
    shown_bills = sh.amount(proof.open_bills, "open_bills")
    figures.append(shown_bills)
    bills_text = f"open bills total {shown_bills}"
    if proof.undone_bills != 0:
        shown_undone_bills = sh.amount(proof.undone_bills, "undone_bills")
        figures.append(shown_undone_bills)
        bills_text += f", less {shown_undone_bills} undone,"
    shown_payables = sh.amount(proof.payables, "payables")
    figures.append(shown_payables)
    bills_text += f" against payables of {shown_payables}"
    parts.append(f"{invoices_text}; {bills_text}.")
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
        held = dict(proof.by_hand).get(proof_row.number) or proof.hand_part.get(proof_row.number)
        if held is not None and proof_row.diff != 0 and not proof.signed:
            shown_held = sh.amount(abs(held), "by_hand", proof_row.number)
            figures.append(shown_held)
            parts.append(f"{proof_row.number} {proof_row.name}: source {shown_source}, books {shown_books}, "
                         f"and {shown_held} that you entered by hand.")
        else:
            parts.append(f"{proof_row.number} {proof_row.name}: source {shown_source}, books {shown_books}.")
    if proof.equity_by_hand != 0:
        side = "credit" if proof.equity_by_hand > 0 else "debit"
        shown_hand = sh.amount(abs(proof.equity_by_hand), "equity_by_hand")
        figures.append(shown_hand)
        parts.append(f"{proof.equity_number} {proof.equity_name} also holds {shown_hand} {side} "
                     "from entries by hand; they are not part of the move.")
    if proof.by_hand:
        shown_hand_amounts = [sh.amount(abs(amount), "by_hand", number) for number, amount in proof.by_hand]
        figures += shown_hand_amounts
        named = ", ".join(f"{shown} on {number}" for shown, (number, _) in zip(shown_hand_amounts, proof.by_hand))
        parts.append("Deliveries and bills that you entered by hand are not part of the move, so they are "
                     f"not counted here: {named}.")
    parts.append("This counts the entries of the move only: opening, opening stock, old open items "
                 "and sign-off. Other entries do not change it.")

    def text(value: Decimal | None) -> str | None:
        return format(quantize(value, currency), "f") if value is not None else None

    data = {"batches": proof.batches, "source_debit": text(proof.source_debit),
            "source_credit": text(proof.source_credit), "books_debit": text(proof.books_debit),
            "books_credit": text(proof.books_credit), "clearing": text(proof.clearing),
            "open_invoices": text(proof.open_invoices), "receivables": text(proof.receivables),
            "open_bills": text(proof.open_bills), "payables": text(proof.payables),
            "stock_source": text(proof.stock_source), "stock_books": text(proof.stock_books),
            "source_net_debit": text(proof.source_net_debit),
            "source_net_credit": text(proof.source_net_credit),
            "equity_by_hand": text(proof.equity_by_hand),
            "undone_invoices": text(proof.undone_invoices), "undone_bills": text(proof.undone_bills),
            "matches": proof.matches,
            "ready": _ready(proof),
            "accounts": [{"account": r.number, "source": text(r.source), "books": text(r.books),
                          "diff": text(r.diff)} for r in proof.rows]}
    if proof.by_hand:
        data["by_hand"] = [{"account": number, "amount": text(abs(amount))} for number, amount in proof.by_hand]
    return Result(" ".join(parts), data, figures, sh.amounts)


def run_verify(ctx: Ctx, inp: MoveinVerify) -> Result:
    return render_proof(compute_proof(ctx), ctx.currency)


CONTRACT = Contract(
    "movein_verify", "move_in", "read",
    "Prove the move ties: the balance that the move gave each account against the balances file, "
    "the open invoices and bills against the receivable and the payable, the stock against the stock "
    "rows, and the clearing account. Reads only; answers at once.",
    MoveinVerify, run=run_verify,
    amounts=("source_debit", "source_credit", "books_debit", "books_credit", "clearing",
             "open_invoices", "receivables", "open_bills", "payables", "stock_source",
             "stock_books", "source", "books", "source_net_debit", "source_net_credit",
             "equity_by_hand", "undone_invoices", "undone_bills", "by_hand"))
CONTRACTS = [CONTRACT]
DECLARES = {
    "tool_areas": {"movein_verify": {"area": "move_in", "place": 90}},
    "uses": [],
    "approval_amounts": [],
    "rights": {},
}
