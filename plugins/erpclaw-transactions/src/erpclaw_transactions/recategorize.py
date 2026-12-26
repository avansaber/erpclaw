"""Move one posted line's amount to another account.

The original posting is never edited: the approval posts one journal dated
like the original that mirrors the line off its account and onto the new one
(cancel by copy: mirror, never edit). Checks in order: (1) the
posting and line exist in this company; (1a) the posting is not reversed;
(1b) the line was not already moved by an earlier recategorize that still
stands; (2) the source is not a control account, not a
line its document can undo and not a stock account; (3) the new account is a
live leaf, not a control account, not a stock account, not the same; (4) the
source is not a year-end close or a reversal; (5) the original date is in an
open period.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger, plugins
from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal
from erpclaw_core.contracts import Amount, ApprovalNeeds, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.money import fmt, quantize, to_decimal
from erpclaw_core.numbering import next_journal_entry_number
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import show_budget_rows

from .listing import CONTROL_TYPES, display_voucher, resolve_line, resolve_posting

NAME = "recategorize_transaction"
NEW_ACCOUNT_LINE = 2  # the line of a move journal that holds the moved amount on the new account


class RecategorizeTransaction(Input):
    voucher: str = Field(min_length=1, max_length=30, description="The voucher number as the owner named it, "
                                                                  "e.g. JE-2026-00004, or the posting number.")
    line: int | None = Field(default=None, ge=1, le=100,
                             description="The line number, when the posting has more than the one line to move.")
    account: str = Field(min_length=1, max_length=200, description="The new account number or name.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """A recategorize is dated like the posting it fixes, so it takes no date."""
        return True


def _is_real_sales(posting: dict) -> bool:
    """A posting with a document id: real documents carry UUID voucher ids,
    so the shape tells real from direct with no document tables."""
    try:
        uuid.UUID(posting["voucher_id"], version=4)
    except ValueError:
        return False
    return True

_ROOT_WORDS = {"asset": "an asset", "liability": "a liability", "equity": "equity",
               "income": "income", "expense": "an expense"}


@dataclass
class RecatPlan:
    posting: dict
    line_no: int
    entry: dict
    src: dict
    dst: dict
    amount: Decimal
    src_side: str
    when: dt.date
    period: dict
    cross: bool
    lines: list[ledger.Line]
    read_set: list[tuple[str, str]]
    currency: str = ""
    rate: Decimal | None = None
    functional: Decimal | None = None

    @property
    def foreign(self) -> bool:
        return self.rate is not None


def _party_name(ctx: Ctx, party_id: str) -> str:
    return ctx.conn.execute(select(m.party.c.name).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == party_id)).scalar_one()


def _reversed(ctx: Ctx, posting_id: str) -> bool:
    """Whether a reversal undid the posting."""
    return ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.reverses_posting_id == posting_id)).first() is not None


def _beside_its_undo(ctx: Ctx, posting: dict) -> bool:
    """Whether the posting stands beside the reversal of its own document: a part of that undo, with no undo of
    its own (the undo of a landed cost whose goods moved on)."""
    return ctx.conn.execute(select(m.posting.c.id).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_id == posting["voucher_id"],
        m.posting.c.id != posting["id"], m.posting.c.reverses_posting_id.is_not(None))).first() is not None


def _prior_recategorize_journal(ctx: Ctx, posting_id: str, entry_id: str) -> str | None:
    """The number of the earliest committed recategorize that moved this line and still stands, or None.

    Matched on the link (the original posting and ledger entry in the card's read set),
    never on the memo text: a manual journal's memo is free text and its read set never
    names another posting's line, so it cannot block by mistake. The memo stays for display.
    A move whose journal was reversed no longer counts: the reversal put the line back on
    its account, so the line moves again from there.
    """
    outcome, approval = m.operation_outcome, m.approval
    rows = ctx.conn.execute(select(
        approval.c.read_set_json, approval.c.operation_key,
        outcome.c.result_json, outcome.c.committed_at).join(
        outcome, outcome.c.approval_id == approval.c.id).where(
        approval.c.company_id == ctx.company_id, approval.c.contract == NAME,
        outcome.c.company_id == ctx.company_id, outcome.c.status == "committed")).all()
    matches: list[tuple[int, str, str]] = []  # (the journal's posting number, committed_at, number)
    for read_set_json, operation_key, result_json, committed_at in rows:
        try:
            pairs = {(r[0], r[1]) for r in json.loads(read_set_json)}
        except (TypeError, ValueError, IndexError, AttributeError):
            continue
        if ("posting", posting_id) not in pairs or ("ledger_entry", entry_id) not in pairs:
            continue
        try:
            number = json.loads(result_json).get("data", {}).get("number")
        except (TypeError, ValueError, AttributeError):
            continue
        if not isinstance(number, str) or not number:
            continue
        journal = ctx.conn.execute(select(m.posting.c.id, m.posting.c.seq).where(
            m.posting.c.company_id == ctx.company_id,
            m.posting.c.operation_key == operation_key)).first()
        if journal is not None and _reversed(ctx, journal.id):
            continue
        matches.append((journal.seq if journal is not None else 10 ** 9, str(committed_at), number))
    if not matches:
        return None
    # Several standing (only books with double moves stored before the change): name the earliest journal.
    return min(matches)[2]


def _moved_by(ctx: Ctx, posting_id: str) -> tuple[str, int] | None:
    """The posting and line that the posting moved, when it is a recategorize journal; else None."""
    number = ctx.conn.execute(select(m.posting.c.operation_key).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.id == posting_id,
        m.posting.c.voucher_type == "journal")).scalar_one_or_none()
    if number is None:
        return None
    approval, outcome = m.approval, m.operation_outcome
    read_set = ctx.conn.execute(select(approval.c.read_set_json).join(
        outcome, outcome.c.approval_id == approval.c.id).where(
        approval.c.company_id == ctx.company_id, approval.c.contract == NAME, approval.c.operation_key == number,
        outcome.c.company_id == ctx.company_id, outcome.c.status == "committed")).scalar_one_or_none()
    if read_set is None:
        return None
    entry_id = next(row[1] for row in json.loads(read_set) if row[0] == "ledger_entry")
    entry = ctx.conn.execute(select(m.ledger_entry.c.posting_id, m.ledger_entry.c.line_no).where(
        m.ledger_entry.c.company_id == ctx.company_id, m.ledger_entry.c.id == entry_id)).one()
    return entry.posting_id, entry.line_no


def _moves_of(ctx: Ctx, posting_id: str, line_no: int) -> list[tuple[str, str]]:
    """The standing moves of one ledger line, first to last, each as its journal's number and posting. A move can be
    moved again from its journal's second line, which is followed."""
    moves: list[tuple[str, str]] = []
    entry = m.ledger_entry
    while True:
        entry_id = ctx.conn.execute(select(entry.c.id).where(
            entry.c.company_id == ctx.company_id, entry.c.posting_id == posting_id,
            entry.c.line_no == line_no)).scalar_one_or_none()
        number = None if entry_id is None else _prior_recategorize_journal(ctx, posting_id, entry_id)
        if number is None:
            return moves
        posting_id = ctx.conn.execute(select(m.posting.c.id).where(
            m.posting.c.company_id == ctx.company_id, m.posting.c.voucher_type == "journal",
            m.posting.c.voucher_id == number)).scalar_one()
        line_no = NEW_ACCOUNT_LINE
        moves.append((number, posting_id))


def line_chain(ctx: Ctx, posting_id: str, line_no: int) -> list[tuple[str, int]]:
    """Every ledger line that has held the amount of this one, as posting and line: from the line that first posted it,
    through each move journal's second line, this line itself, and on to where the standing moves took it. A move
    journal's first line takes the amount off the old account, so nothing before it held what a move of it holds. The
    lines before this one are named whether or not their moves were undone since."""
    here = (posting_id, line_no)
    before = [here]
    while before[0][1] == NEW_ACCOUNT_LINE and (source := _moved_by(ctx, before[0][0])) is not None:
        before.insert(0, source)
    after = [(moved_to, NEW_ACCOUNT_LINE) for start in dict.fromkeys([before[0], here])
             for _, moved_to in _moves_of(ctx, *start)]
    return list(dict.fromkeys([*before, *after]))


def _check_disposals(ctx: Ctx, posting: dict, line_no: int) -> None:
    """Refuse while a disposal that still stands counts the line, or counts a line that the same amount came from or
    went to by a move: the move would take that figure away a second time. So both lines of a move journal are held
    with the line it moved. No refusal when the fixed assets app is off in these books."""
    is_move = _moved_by(ctx, posting["id"]) is not None
    chain = line_chain(ctx, posting["id"], NEW_ACCOUNT_LINE if is_move else line_no)
    found: dict[str, list[str]] = {"proceeds": [], "cost": []}
    direct = False
    for member in dict.fromkeys([(posting["id"], line_no), *chain]):
        try:
            held = call_service(ctx, "transactions", "fixed_assets.disposals_of_posting",
                                {"posting_id": member[0], "line": member[1]})
        except Refusal as exc:
            if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "fixed_assets":
                raise
            return
        for kind, numbers in found.items():
            numbers.extend(number for number in held[kind] if number not in numbers)
        if member == (posting["id"], line_no):
            direct = bool(held["proceeds"] or held["cost"])
    assets = found["proceeds"] or found["cost"]
    if not assets:
        return
    names = ", ".join(assets)
    one = len(assets) == 1
    named = f"asset {names}" if one else f"assets {names}"
    disposed = f"which {'is' if one else 'are'} disposed of"
    if found["proceeds"]:
        why = f"is counted as the proceeds of the sale of {named}"
        if not direct:
            why = f"belongs to a move of the line that is counted as the proceeds of the sale of {named}"
    else:
        why = f"is the cost of {named}, {disposed}"
        if not direct:
            why = f"belongs to a move of the cost of {named}, {disposed}"
    raise Refusal(f"Line {line_no} of {display_voucher(ctx, posting)} {why}, so it cannot be moved. Reverse the "
                  f"{'disposal' if one else 'disposals'} of {names} first, then move the line.", "held_by_disposal")


def _check_freights(ctx: Ctx, posting: dict, line_no: int) -> None:
    """Refuse while a freight that still stands uses the bill that first posted the line (or the line a move came
    from): the freight gives what the bill posted on its account, so the line stays where the freight found it. No
    refusal when the stock app is off in these books."""
    is_move = _moved_by(ctx, posting["id"]) is not None
    first = line_chain(ctx, posting["id"], NEW_ACCOUNT_LINE if is_move else line_no)[0]
    source = posting if first[0] == posting["id"] else dict(ctx.conn.execute(select(m.posting).where(
        m.posting.c.company_id == ctx.company_id, m.posting.c.id == first[0])).mappings().one())
    if source["voucher_type"] != "supplier_bill":
        return
    bill = display_voucher(ctx, source)
    try:
        freights = call_service(ctx, "transactions", "stock.landed_costs_of_bill", {"bill": bill})["numbers"]
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "stock":
            raise
        return
    if not freights:
        return
    names = ", ".join(freights)
    line = (f"line {line_no} of it" if source is posting else
            f"line {line_no} of {display_voucher(ctx, posting)}, which came from it,")
    raise Refusal(f"{names} {'uses' if len(freights) == 1 else 'use'} the freight of {bill}, so {line} cannot be "
                  f"moved. Undo {names} first, then move the line.", "held_by_freight", freights=freights)


def _wages_part(part: dict) -> str:
    """What one standing answer says that a payment paid, in the words of a refusal."""
    if part["kind"] == "run":
        return f"wages of pay run {part['owed']}"
    if part["kind"] == "opening":
        return "wages of the opening balance"
    if part["kind"] == "journal":
        return f"wages of {part['owed']}"
    return "more than was owed"


def _check_pay_links(ctx: Ctx, posting: dict, line_no: int) -> None:
    """Refuse while a standing answer names the entry: as wages that a payment paid (a move would change what was
    owed), or as a payment of a pay run, the opening balance, wages booked by hand or more than owed (a move would
    change what the answer says was paid, or what it was paid with). No refusal when the payroll import app is off
    in these books."""
    try:
        found = call_service(ctx, "transactions", "payroll_import.links_of_posting", {"posting_id": posting["id"]})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "payroll_import":
            raise
        return
    entry = display_voucher(ctx, posting)
    payments = found["owed_by"]
    if payments:
        names = ", ".join(payments)
        one = len(payments) == 1
        raise Refusal(f"Line {line_no} of {entry} booked wages that {names} {'pays' if one else 'pay'}, so it cannot "
                      f"be moved. Take back the {'answer' if one else 'answers'} of {names} that "
                      f"{'names' if one else 'name'} {entry} first, then move the line.", "held_by_pay_run")
    runs = found["runs"]
    if any(part["kind"] != "run" for part in found["paid"]):
        parts = list(dict.fromkeys(_wages_part(part) for part in found["paid"]))
        said = ", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else parts[0]
        one = len(found["paid"]) == 1
        raise Refusal(f"Line {line_no} of {entry} belongs to a payment that pays {said}, so it cannot be moved. "
                      f"Take back the {'answer' if one else 'answers'} of {entry} first, then move the line.",
                      "held_by_pay_run")
    if not runs:
        return
    names = ", ".join(runs)
    one = len(runs) == 1
    raise Refusal(f"Line {line_no} of {entry} belongs to a payment linked to pay "
                  f"{'run' if one else 'runs'} {names}, so it cannot be moved. Take back the "
                  f"{'link' if one else 'links'} to {names} first, then move the line.", "held_by_pay_run")


def plan_recategorize(ctx: Ctx, inp: RecategorizeTransaction) -> RecatPlan:
    posting = resolve_posting(ctx, inp.voucher)
    entry, line_no = resolve_line(ctx, posting, inp.voucher, inp.line)
    if _reversed(ctx, posting["id"]):
        # the reversal already took each line off its account; a move would take it off a second time
        raise Refusal(f"{inp.voucher} is already reversed, so its lines are not moved.", "already_reversed")
    prior_journal = _prior_recategorize_journal(ctx, posting["id"], entry["id"])
    if prior_journal is not None:
        raise Refusal(f"{inp.voucher} line {line_no} was already moved by {prior_journal}. "
                      f"Recategorize {prior_journal} line 2 instead.",
                      "already_recategorized")
    src = dict(ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == entry["account_id"])).mappings().one())
    owner, decl = plugins.owner_of_voucher_type(posting["voucher_type"])
    if src["account_type"] in CONTROL_TYPES:
        doc = decl.source if decl is not None and decl.source else "that document"
        who = _party_name(ctx, entry["party_id"])
        if src["account_type"] == "receivable":
            raise Refusal(f"What {who} owes changes only through {doc}; ask to fix that document.",
                          "control_account")
        raise Refusal(f"What is owed to {who} changes only through {doc}; ask to fix that document.",
                      "control_account")
    is_reversal = (posting["voucher_type"].endswith(":reversal")
                   or posting["reverses_posting_id"] is not None)
    if not is_reversal and (decl is None or decl.moves == "protected"):
        if decl is not None and decl.direct_lines_move and not _is_real_sales(posting):
            pass  # a posting with no document id stays movable
        else:
            if decl is not None and decl.undo_action is None and _beside_its_undo(ctx, posting):
                raise Refusal(f"This belongs to {display_voucher(ctx, posting)}, which is already undone. "
                              f"{decl.undo[:1].upper()}{decl.undo[1:]}.", "already_reversed")
            if decl is not None:
                label, undo = decl.label, decl.undo
                raise Refusal(f"{inp.voucher} is {label}; to fix it, {undo} and record it again.",
                              "document_has_undo")
            if owner is not None:
                title = plugins.title_of(owner) or owner
                raise Refusal(f"{inp.voucher} is a document of {title}; to fix it, undo that document "
                              "and record it again.", "document_has_undo")
            raise Refusal(f"{inp.voucher} is a document; to fix it, undo that document and record it again.",
                          "document_has_undo")
    if src["account_type"] == "stock":
        raise Refusal(f"{src['number']} {src['name']} can only be changed by stock actions: "
                      "goods received, opening stock, a stock count.", "stock_account")
    if src["account_type"] == "stock_received_not_billed":
        raise Refusal("2300 Stock Received Not Billed changes only through receipts, bills, returns and "
                      "supplier credits.", "stock_account")
    dst = find_account(ctx, inp.account)
    if dst["account_type"] in CONTROL_TYPES:
        if dst["account_type"] == "receivable":
            raise Refusal(f"{dst['number']} {dst['name']} holds what customers owe; it changes only through "
                          "an invoice or a payment. Name another account.", "control_account")
        raise Refusal(f"{dst['number']} {dst['name']} holds what is owed to suppliers; it changes only "
                      "through a bill or a payment. Name another account.", "control_account")
    if dst["account_type"] == "stock":
        raise Refusal(f"{dst['number']} {dst['name']} can only be changed by stock actions: "
                      "goods received, opening stock, a stock count.", "stock_account")
    if dst["account_type"] == "stock_received_not_billed":
        raise Refusal("2300 Stock Received Not Billed changes only through receipts, bills, returns and "
                      "supplier credits.", "stock_account")
    if dst["id"] == src["id"]:
        raise Refusal(f"{inp.voucher} line {line_no} is already on {dst['number']} {dst['name']}.",
                      "same_account")
    if (posting["voucher_type"] == "year_end_close" or posting["reverses_posting_id"] is not None
            or posting["voucher_type"].endswith(":reversal")):
        raise Refusal("A year-end closing entry is not reclassified.", "close_not_reclassified")
    period = ledger.open_period(ctx, posting["posting_date"])
    ccy = entry["currency"] or ctx.currency
    foreign = ccy != ctx.currency
    rate = to_decimal(entry["rate"]) if foreign else None
    zero = quantize(Decimal(0), ctx.currency)
    if entry["debit"] > 0:
        amount, src_side = entry["debit"], "debit"
        func = entry["functional_debit"]
        if foreign:
            # a foreign line mirrors with its currency, rate and functional amounts, as a
            # reversal does: a home-currency mirror would book the FX difference away
            lines = [ledger.Line(src["id"], credit=amount, currency=ccy, rate=rate,
                                 functional_debit=zero, functional_credit=func),
                     ledger.Line(dst["id"], debit=amount, currency=ccy, rate=rate,
                                 functional_debit=func, functional_credit=zero)]
        else:
            lines = [ledger.Line(src["id"], credit=amount), ledger.Line(dst["id"], debit=amount)]
    else:
        amount, src_side = entry["credit"], "credit"
        func = entry["functional_credit"]
        if foreign:
            lines = [ledger.Line(src["id"], debit=amount, currency=ccy, rate=rate,
                                 functional_debit=func, functional_credit=zero),
                     ledger.Line(dst["id"], credit=amount, currency=ccy, rate=rate,
                                 functional_debit=zero, functional_credit=func)]
        else:
            lines = [ledger.Line(src["id"], debit=amount), ledger.Line(dst["id"], credit=amount)]
    # The engine's own posting checks (a group or frozen account, the balance):
    # the order above already refused what it names first.
    ledger.check_post(ctx, posting["posting_date"], "journal", None, lines)
    # Asked last: any other ground for a refusal is told first, so reversing the disposal does lead to the move.
    _check_disposals(ctx, posting, line_no)
    _check_freights(ctx, posting, line_no)
    _check_pay_links(ctx, posting, line_no)
    rows = [("company", ctx.company_id), ("posting", posting["id"]), ("ledger_entry", entry["id"]),
            ("account", src["id"]), ("account", dst["id"]), ("fiscal_period", period["id"])]
    return RecatPlan(posting, line_no, entry, src, dst, amount, src_side, posting["posting_date"],
                     period, src["root_type"] != dst["root_type"], lines, rows,
                     ccy, rate, to_decimal(func) if foreign else None)


def _moved(sh: Shown, ctx: Ctx, plan: RecatPlan) -> str:
    """The moved figure as the card and result show it: both monies when foreign."""
    if not plan.foreign:
        return sh.amount(plan.amount)
    assert plan.functional is not None
    return (f"{fmt(plan.amount, plan.currency)} {plan.currency} = "
            f"{sh.amount(plan.functional)} {ctx.currency}")


def _budget_preview(ctx, when, posting):
    lines = [{"account_id": ln.account_id, "date": when.isoformat(),
              "debit": str(ln.debit if ln.functional_debit is None else ln.functional_debit),
              "credit": str(ln.credit if ln.functional_credit is None else ln.functional_credit),
              "dimensions": ln.dimensions} for ln in posting]
    try:
        return call_service(ctx, "transactions", "budgets.spend_left", {"lines": lines})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
        return {"rows": [], "read_set": [], "asks": False}


def preview_recategorize(ctx: Ctx, inp: RecategorizeTransaction) -> Preview:
    plan = plan_recategorize(ctx, inp)
    sh = Shown(ctx.currency)
    sh.title("Recategorize a transaction")
    sh.line("Voucher", display_voucher(ctx, plan.posting))
    sh.line("Date", f"{plan.when:%d %b %Y}")
    sh.line("Line", f"{_moved(sh, ctx, plan)} {plan.src_side} on {plan.src['number']} {plan.src['name']}")
    sh.line("New account", f"{plan.dst['number']} {plan.dst['name']}")
    if plan.cross:
        sh.line("Warning", f"This moves {_moved(sh, ctx, plan)} from "
                           f"{_ROOT_WORDS[plan.src['root_type']]} to {_ROOT_WORDS[plan.dst['root_type']]}.")
    by_id = {plan.src["id"]: plan.src, plan.dst["id"]: plan.dst}
    for ln in plan.lines:
        acc = by_id[ln.account_id]
        if ln.debit > 0:
            side, value, func = "debit", ln.debit, ln.functional_debit
        else:
            side, value, func = "credit", ln.credit, ln.functional_credit
        if plan.foreign:
            assert func is not None
            sh.book(f"{acc['number']} {acc['name']} {side} {fmt(value, plan.currency)} "
                    f"{plan.currency} = {sh.amount(func)} {ctx.currency}")
        else:
            sh.book(f"{acc['number']} {acc['name']} {side} {sh.amount(value)}")
    budget = _budget_preview(ctx, plan.when, plan.lines)
    show_budget_rows(sh, budget["rows"])
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set},
                                      sort_keys=True).encode()).hexdigest()
    # the approval amount: the moved line in the books currency
    moved = plan.functional if plan.foreign else plan.amount
    return Preview(card, token, needs=ApprovalNeeds(amount=to_decimal(moved)),
                   policy_class="ask" if budget["asks"] else None)


def recategorize_read_set(ctx: Ctx, inp: RecategorizeTransaction) -> list[tuple[str, str]]:
    plan = plan_recategorize(ctx, inp)
    return [*plan.read_set, *map(tuple, _budget_preview(ctx, plan.when, plan.lines)["read_set"])]


def commit_recategorize(ctx: Ctx, inp: RecategorizeTransaction, key: str) -> Result:
    ledger.lock_chain(ctx)  # before the plan's checks, so no link can be made between them and the move
    plan = plan_recategorize(ctx, inp)
    number = next_journal_entry_number(ctx, plan.when)
    posted = ledger.post(ctx, plan.when, "journal", number, plan.lines,
                         memo=f"reclassifies posting {plan.posting['seq']} line {plan.line_no}", operation_key=key)
    try:
        call_service(ctx, "transactions", "budgets.check_spend", {
            "posting_ids": [posted.posting_id], "operation_key": key, "document": number})
    except Refusal as exc:
        if exc.code != "plugin_not_enabled" or exc.data.get("plugin") != "budgets":
            raise
    sh = Shown(ctx.currency)
    if not plan.foreign:
        shown = sh.amount(plan.amount, "amount", number)
        text = (f"Moved {shown} {ctx.currency} from {plan.src['number']} {plan.src['name']} "
                f"to {plan.dst['number']} {plan.dst['name']} ({number}, dated {plan.when:%d %b %Y}).")
        return Result(text, {"number": number, "amount": format(quantize(plan.amount, ctx.currency), "f")},
                      [shown], sh.amounts)
    assert plan.functional is not None and plan.rate is not None
    functional_text = sh.amount(plan.functional, "amount", number)
    shown = f"{fmt(plan.amount, plan.currency)} {plan.currency} = {functional_text} {ctx.currency}"
    text = (f"Moved {shown} from {plan.src['number']} {plan.src['name']} "
            f"to {plan.dst['number']} {plan.dst['name']} ({number}, dated {plan.when:%d %b %Y}).")
    return Result(text, {"number": number, "amount": format(plan.amount, "f"),
                         "currency": plan.currency, "rate": format(plan.rate, "f")},
                  [shown], sh.amounts)


def recategorize_by_key(ctx: Ctx, key: str) -> Result | None:
    outcome, approval = m.operation_outcome, m.approval
    raw = ctx.conn.execute(select(outcome.c.result_json).join(approval, approval.c.id == outcome.c.approval_id).where(
        outcome.c.company_id == ctx.company_id, outcome.c.key == key, outcome.c.status == "committed",
        approval.c.contract == NAME)).scalar_one_or_none()
    if raw is None:
        return None
    result = json.loads(raw)
    return Result(result["text"], result.get("data", {}), result.get("figures", []),
                  [Amount(**a) for a in result.get("amounts", [])])


CONTRACT = WriteContract(
    NAME, "transactions", "write",
    "Move one posted line's amount to another account with an adjustment dated like the original.",
    RecategorizeTransaction, preview=preview_recategorize, commit=commit_recategorize,
    find_by_operation_key=recategorize_by_key, read_set=recategorize_read_set,
    amounts=("amount",), moves_money=True, policy_class="routine",
    no_date_reason={"en": "A recategorize is dated like the posting it fixes."})
