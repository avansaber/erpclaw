"""Sign off the move: empty the clearing account with one journal.

All that the clearing account holds moves into opening balance
equity through the journal service, dated the books' start. A zero clearing
signs off with no posting. Anything that will still not tie after the
sign-off is a warning on the card, never a refusal.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from erpclaw_core import earlier_books as earlier, ledger
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import ApprovalNeeds, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.money import fmt, quantize, to_decimal
from erpclaw_core.plugins import call_service
from erpclaw_core.setup import books_start

from .batches import find_batch, refuse_if_signed_off, signed_off
from .tables import batch, signoff
from .verify import ZERO, Proof, after_sign_off, clearing_held, compute_proof


class MoveinSignOff(earlier.EarlierFields):
    """Sign off the move. When old open items exist and no answer about the earlier books stands, the card also
    carries that answer: yes, no or unknown ("I do not know"), with the accounts and the tax that go with yes."""

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


@dataclass
class Plan:
    start: date
    clearing: Decimal
    clearing_account: dict
    equity_account: dict
    batches: list
    preview: dict | None


def _journal_input(ctx: Ctx, plan: Plan) -> dict:
    size = format(quantize(abs(plan.clearing), ctx.currency), "f")
    money = {"value": size, "currency": ctx.currency}
    if plan.clearing < 0:
        lines = [{"account_id": plan.clearing_account["id"], "debit": money, "credit": None},
                 {"account_id": plan.equity_account["id"], "debit": None, "credit": money}]
    else:
        lines = [{"account_id": plan.clearing_account["id"], "debit": None, "credit": money},
                 {"account_id": plan.equity_account["id"], "debit": money, "credit": None}]
    clearing = plan.clearing_account
    equity = plan.equity_account
    memo = (f"Move-in sign-off: {clearing['number']} {clearing['name']} "
            f"into {equity['number']} {equity['name']}")
    return {"date": plan.start.isoformat(), "memo": memo, "lines": lines}


def _plan(ctx: Ctx) -> Plan:
    done = None
    try:
        refuse_if_signed_off(ctx)
    except Refusal:
        # The frame owns the signed-off gate; the sign-off names its own
        # journal and day, so it phrases the refusal itself.
        done = signed_off(ctx)
    if done is not None:
        when = done["signed_on"]
        if done["journal_number"]:
            text = f"This move was signed off on {when:%d %b %Y} ({done['journal_number']})."
        else:
            text = f"This move was signed off on {when:%d %b %Y}."
        raise Refusal(text, "movein_signed_off")
    if find_batch(ctx) is None:
        raise Refusal("No file has been imported in these books; there is nothing to sign off.",
                      "movein_nothing_to_sign")
    batches = [dict(r) for r in ctx.conn.execute(select(batch).where(
        batch.c.company_id == ctx.company_id, batch.c.state == "committed")
        .order_by(batch.c.number)).mappings()]
    start = books_start(ctx)
    clearing_account = ledger.account_by_type(ctx, "opening_clearing")
    clearing = clearing_held(ctx, clearing_account["id"])
    equity_account = ledger.account_by_type(ctx, "opening_balance")
    plan = Plan(start, clearing, clearing_account, equity_account, batches, None)
    if clearing != 0:
        plan.preview = call_service(ctx, "move_in", "journal.preview_entry",
                                    _journal_input(ctx, plan))
    return plan


def _preview_lines(plan: Plan) -> list:
    """The journal preview's two lines, each with its account and plain debit and credit."""
    return list(plan.preview["lines"])


def _book_texts(sh: Shown, plan: Plan):
    """Each books line in turn; the caller books it at once, so its one figure attaches to it."""
    for line in _preview_lines(plan):
        debit = to_decimal(line["debit"])
        credit = to_decimal(line["credit"])
        where = f"{line['account_number']} {line['account_name']}"
        if debit != 0:
            yield f"Debit {sh.amount(debit)} on {where}"
        else:
            yield f"Credit {sh.amount(credit)} on {where}"


NO_LIST_WARNING = ("No list of all balances came in from the old books. These books take no such list after the "
                   "sign-off, so bring it in first if you have one.")


def _warnings(ctx: Ctx, sh: Shown, plan: Plan, proof: Proof):
    """Each warning in turn; the caller warns at once, so its figures attach to it."""
    books_debit, books_credit, new_equity = after_sign_off(proof, plan.clearing_account["id"],
                                                           plan.equity_account["id"])
    if proof.open_invoices - proof.undone_invoices != proof.receivables:
        shown_open = sh.amount(proof.open_invoices - proof.undone_invoices)
        shown_held = sh.amount(proof.receivables)
        yield (f"After the sign-off, open invoices of {shown_open} will still differ "
               f"from receivables of {shown_held}.")
    if proof.open_bills - proof.undone_bills != proof.payables:
        shown_open = sh.amount(proof.open_bills - proof.undone_bills)
        shown_held = sh.amount(proof.payables)
        yield (f"After the sign-off, open bills of {shown_open} will still differ "
               f"from payables of {shown_held}.")
    if proof.stock_source is not None and proof.stock_source != proof.stock_books:
        shown_source = sh.amount(proof.stock_source)
        shown_books = sh.amount(proof.stock_books)
        yield (f"After the sign-off, the stock rows of {shown_source} will still differ "
               f"from stock of {shown_books}.")
    if (proof.source_net_debit is not None and proof.source_net_credit is not None
            and (proof.source_net_debit != books_debit or proof.source_net_credit != books_credit)):
        shown_debit = sh.amount(proof.source_net_debit)
        shown_credit = sh.amount(proof.source_net_credit)
        shown_books_debit = sh.amount(books_debit)
        shown_books_credit = sh.amount(books_credit)
        yield (f"After the sign-off, the source totals of {shown_debit} and {shown_credit} will "
               f"still differ from the books totals of {shown_books_debit} and {shown_books_credit}.")
    by_hand = dict(proof.by_hand)
    for proof_row in proof.rows:
        books = new_equity if proof_row.account_id == plan.equity_account["id"] else proof_row.books
        if books != proof_row.source:
            shown_source = sh.amount(proof_row.source)
            shown_books = sh.amount(books)
            held = by_hand.get(proof_row.number)
            because = ""
            if (held is not None and proof_row.account_id != plan.equity_account["id"]
                    and abs(books - proof_row.source) == abs(held)):
                because = f", because you entered {sh.amount(abs(held))} by hand"
            yield (f"After the sign-off, {proof_row.number} {proof_row.name} will still differ "
                   f"from the source: source {shown_source}, books {shown_books}{because}.")


def _earlier_plan(ctx: Ctx, inp: MoveinSignOff) -> tuple[earlier.Plan | None, earlier.Answer | None, list,
                                                        earlier.OldWages]:
    """The answer about the earlier books that this card gives (None when it gives none), the answer that stands,
    the old items and the old wages. Asks once, with a refusal, when old items or old wages exist, no answer stands
    and none is given."""
    items = earlier.old_items(ctx, "move_in")
    wages = earlier.old_wages(ctx, "move_in")
    standing = earlier.earlier_books(ctx)
    if inp.earlier_books is None:
        if (items or wages.amount) and standing is None:
            raise Refusal(earlier.question(ctx, items, wages), earlier.QUESTION_CODE)
        return None, standing, items, wages
    return earlier.plan_answer(ctx, "move_in", inp, items=items, wages=wages), standing, items, wages


def _earlier_token(given: earlier.Plan | None, standing: earlier.Answer | None, items: list,
                   wages: earlier.OldWages) -> list:
    if given is not None:
        return earlier.token_parts(given)
    sales, bills = earlier.totals(items)
    return [standing.id if standing else "none", "kept", format(sales, "f"), format(bills, "f"),
            format(wages.amount, "f")]


def _sign_off_token(plan: Plan, extra: list) -> str:
    parts = [plan.start.isoformat(), format(plan.clearing, "f"), plan.clearing_account["id"],
             plan.equity_account["id"]]
    parts += [str(b["number"]) for b in plan.batches]
    if plan.preview is not None:
        parts.append(json.dumps(plan.preview["lines"], sort_keys=True, default=str))
    return state_token(*parts, *extra)


def preview_sign_off(ctx: Ctx, inp: MoveinSignOff) -> Preview:
    plan = _plan(ctx)
    given, standing, items, wages = _earlier_plan(ctx, inp)
    proof = compute_proof(ctx)
    sh = Shown(ctx.currency)
    sh.title("Sign off the move")
    sh.line("Clearing", f"{sh.amount(plan.clearing)} {ctx.currency}")
    if plan.clearing == 0:
        clearing = plan.clearing_account
        zero = format(quantize(ZERO, ctx.currency), "f")
        sh.line("Posting", f"Nothing to move: {clearing['number']} {clearing['name']} is at {zero}. "
                           "Approving records the sign-off.")
    else:
        for text in _book_texts(sh, plan):
            sh.book(text)
    if proof.source_debit is None:
        sh.warning(NO_LIST_WARNING)
    if given is not None:
        earlier.card_rows(ctx, sh, given)
    elif standing is not None:
        earlier.standing_line(ctx, sh, earlier.Plan("unknown", items, standing, wages))
    for warning in _warnings(ctx, sh, plan, proof):
        sh.warning(warning)
    preview = Preview(sh.card(), _sign_off_token(plan, _earlier_token(given, standing, items, wages)))
    preview.needs = ApprovalNeeds(amount=quantize(abs(plan.clearing), ctx.currency))
    return preview


def read_set_sign_off(ctx: Ctx, inp: MoveinSignOff) -> list[tuple[str, str]]:
    plan = _plan(ctx)
    pairs = {(table, key) for table, key in plan.preview["read_set"]} if plan.preview else set()
    pairs.add(("account", plan.clearing_account["id"]))
    for entry in plan.batches:
        pairs.add(("movein_batch", entry["id"]))
    standing = earlier.earlier_books(ctx)
    if standing is not None:
        pairs.add(("earlier_books", standing.id))
    return sorted(pairs)


def _result(ctx: Ctx, clearing_account: dict, equity_account: dict, number: str | None,
            moved: str) -> Result:
    clearing = clearing_account
    equity = equity_account
    if number is None:
        zero = fmt(ZERO, ctx.currency)
        text = (f"Signed off the move: nothing to move, {clearing['number']} {clearing['name']} "
                f"is at {zero}.")
        return Result(text, {"number": number, "moved": moved}, [zero], [])
    size = fmt(abs(to_decimal(moved)), ctx.currency)
    text = (f"Signed off the move: {number} moved {size} {ctx.currency} from "
            f"{clearing['number']} {clearing['name']} into {equity['number']} {equity['name']}.")
    return Result(text, {"number": number, "moved": moved}, [size], [])


def commit_sign_off(ctx: Ctx, inp: MoveinSignOff, key: str) -> Result:
    ledger.lock_chain(ctx)
    plan = _plan(ctx)
    given, _, _, _ = _earlier_plan(ctx, inp)
    number = None
    if plan.clearing != 0:
        made = call_service(ctx, "move_in", "journal.make_entry", _journal_input(ctx, plan))
        number = made["number"]
    moved = format(quantize(plan.clearing, ctx.currency), "f")
    row_id = new_id()
    ctx.conn.execute(signoff.insert().values(
        id=row_id, company_id=ctx.company_id, signed_on=ctx.today, moved=moved,
        journal_number=number, journal_voucher_id=number, created_by=ctx.actor,
        created_at=now(), operation_key=key))
    audit(ctx, "movein_sign_off", "movein_signoff", row_id,
          detail={"number": number, "moved": moved})
    if given is not None and given.answer != "unknown":
        call_service(ctx, "move_in", "core.write_earlier_books", {
            "earlier_books": given.answer, "income_account": inp.income_account, "cost_account": inp.cost_account,
            "wage_account": inp.wage_account, "tax_inside": [t.model_dump() for t in inp.tax_inside],
            "left_out_bills": list(inp.left_out_bills), "card_key": key})
    return _result(ctx, plan.clearing_account, plan.equity_account, number, moved)


def sign_off_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(signoff).where(
        signoff.c.company_id == ctx.company_id, signoff.c.operation_key == key)).mappings().first()
    if row is None:
        return None
    row = dict(row)
    clearing_account = ledger.account_by_type(ctx, "opening_clearing")
    equity_account = ledger.account_by_type(ctx, "opening_balance")
    return _result(ctx, clearing_account, equity_account, row["journal_number"], row["moved"])


CONTRACT = WriteContract(
    "movein_sign_off", "move_in", "write",
    "Sign off the move: move the clearing account into opening balance equity with one journal, "
    "and record the sign-off.",
    MoveinSignOff, preview=preview_sign_off, commit=commit_sign_off,
    find_by_operation_key=sign_off_by_key, read_set=read_set_sign_off,
    moves_money=True, policy_class="ask", amounts=("total",),
    no_date_reason={"en": "The sign-off journal posts on the books' start."})
CONTRACTS = [CONTRACT]
DECLARES = {
    "tool_areas": {"movein_sign_off": {"area": "move_in", "place": 100}},
    "uses": ["journal.preview_entry?", "journal.make_entry?", "sales.old_invoices?", "payroll_import.map_accounts?",
             "core.write_earlier_books?"],
    "approval_amounts": ["movein_sign_off"],
    "rights": {},
}
