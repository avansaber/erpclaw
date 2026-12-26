"""An entry from a bank statement line, matched to the line.

One card makes the entry for one unmatched line: an expense, a transfer,
or a payment. The date and the amount come from the line itself; the person
names the kind, the other account and the party, or takes what a rule
proposes. Each kind posts through the service of the plugin that owns it,
and approval links the line to the entry it made, so the line counts as
matched afterwards.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import ledger
from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, audit, new_id
from erpclaw_core.contracts import Amount, ApprovalNeeds, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.masters import customers, find_customer, find_supplier, suppliers
from erpclaw_core.money import fmt, to_decimal
from erpclaw_core.payables import paying_account
from erpclaw_core.plugins import call_service
from erpclaw_core.previews import require_bank_or_clearing, show_budget_rows

from . import outstanding as rule
from . import repeats
from . import tables as t
from . import rule_match

NAME = "post_line_entry"
CALLER = "bank"

JOURNAL_PREVIEW = "journal.preview_entry"
JOURNAL_MAKE = "journal.make_entry"
TRANSFER_PREVIEW = "transfer.preview_transfer"
TRANSFER_MAKE = "transfer.make_transfer"
CUSTOMER_PREVIEW = "sales.preview_customer_payment"
CUSTOMER_MAKE = "sales.make_customer_payment"
SUPPLIER_PREVIEW = "core.preview_supplier_payment"
SUPPLIER_MAKE = "core.make_supplier_payment"

CONTROL_TYPES = ("receivable", "payable")
KINDS = ("expense", "transfer", "payment")

# A money figure inside a service row's own words, in order: never a part of
# a longer number, so a document number or a year is not one.
FIGURE_IN_WORDS = re.compile(r"(?<![\d.,])\d[\d,]*\.\d{2}(?![\d])")


class PostLineEntry(Input):
    account: str = Field(min_length=1, max_length=200,
                         description="The bank account of the statement, by name or number.")
    statement: str = Field(min_length=1, max_length=200,
                           description="The imported statement name, e.g. november.csv.")
    line_no: int = Field(ge=1, le=1000000,
                         description="The line's number on the statement.")
    entry_kind: Literal["expense", "transfer", "payment"] | None = Field(
        default=None, description="Which entry this line makes: an expense, a transfer or a payment.")
    to_account: str | None = Field(
        default=None, min_length=1, max_length=200,
        description="The expense account or the other bank account, by name or number.")
    party: str | None = Field(
        default=None, min_length=1, max_length=200,
        description="A customer or supplier name, for a payment.")
    memo: str | None = Field(default=None, max_length=200,
                             description="A short note stored on the entry.")


def _statements_for(ctx: Ctx, account_id: str, name: str) -> list[dict]:
    rows = ctx.conn.execute(select(t.statement).where(
        t.statement.c.company_id == ctx.company_id, t.statement.c.account_id == account_id,
        t.statement.c.name == name).order_by(
        t.statement.c.created_at.desc(), t.statement.c.id.desc())).mappings().all()
    return [dict(r) for r in rows]


def _line_by_no(ctx: Ctx, statement_id: str, line_no: int) -> dict | None:
    row = ctx.conn.execute(select(t.statement_line).where(
        t.statement_line.c.statement_id == statement_id,
        t.statement_line.c.line_no == line_no)).mappings().first()
    return dict(row) if row is not None else None


def _account_by_id(ctx: Ctx, account_id: str) -> dict | None:
    row = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().first()
    return dict(row) if row is not None else None


def _party_by_id(ctx: Ctx, party_id: str) -> dict | None:
    row = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == party_id)).mappings().first()
    return dict(row) if row is not None else None


def _party_choices(ctx: Ctx) -> tuple[list[str], list[dict]]:
    names = sorted({r["name"] for r in [*customers(ctx), *suppliers(ctx)]})
    return names, [{"label": n, "ref": n} for n in names]


def _closings(ctx: Ctx, account_id: str) -> tuple[rule.Closing, ...]:
    rows = ctx.conn.execute(select(t.run).where(
        t.run.c.company_id == ctx.company_id, t.run.c.account_id == account_id).order_by(
        t.run.c.created_at, t.run.c.id)).mappings().all()
    return tuple(rule.Closing(r["statement_id"], r["statement_date"], to_decimal(r["closing_balance"]),
                              r["created_at"], r["lines_to"] is None, None, r["lines_to"]) for r in rows)


def _pairs_of(ctx: Ctx, line_id: str) -> list[dict]:
    rows = ctx.conn.execute(select(t.link).where(
        t.link.c.company_id == ctx.company_id, t.link.c.statement_line_id == line_id).order_by(
        t.link.c.id)).mappings().all()
    return [dict(r) for r in rows]


def _counted_refusal(statement: dict, line: dict, run_day, closed_name: str | None = None) -> Refusal:
    """The closing that counts the line may be the closing of another file of the account: then it is named."""
    day = f"{run_day.day} {run_day:%b %Y}"
    if closed_name and closed_name != statement["name"]:
        return Refusal(f"The closing of {closed_name} on {day} counts line {line['line_no']} of "
                       f"{statement['name']}. Open {closed_name} again first with reopen_statement, then make the "
                       "entry.", "line_counted", field="line_no")
    return Refusal(f"A closing of {day} counts line {line['line_no']} of "
                   f"{statement['name']}. Open it again first with reopen_statement, then make the entry.",
                   "line_counted", field="line_no")


def _rest_of_line(ctx: Ctx, account: dict, statement: dict, line: dict) -> tuple[Decimal, list[dict]]:
    """What the entry from this line books: the line less the pairs that a person named, and the pairs of the
    engine that give way. A line that a closing counts is refused. Returns (rest, the pairs that give way)."""
    closings = _closings(ctx, account["id"])
    added = line.get("added_at") or statement["created_at"]
    pairs = _pairs_of(ctx, line["id"])
    bank = rule.BankLine(line["id"], statement["id"], line["line_no"], line["line_date"],
                         to_decimal(line["amount"]), added,
                         tuple(rule.Pair(p["id"], to_decimal(p["allocated_amount"]), p["pair_kind"]) for p in pairs))
    acc = rule.Account(Decimal(0), line["line_date"], (), (bank,),
                       (rule.Statement(statement["id"], statement["created_at"],
                                       statement["status"] == "reconciled"),), closings)
    if rule.counted(acc, line["id"]):
        first = min((r for r in closings if r.day >= line["line_date"] and (r.old or added <= r.upto)),
                    key=lambda r: r.day)
        name = ctx.conn.execute(select(t.statement.c.name).where(t.statement.c.id == first.statement)).scalar()
        raise _counted_refusal(statement, line, first.day, name)
    try:
        rest, gone = rule.entry_from_line(acc, line["id"])
    except rule.Refused as err:
        raise Refusal(err.args[0], err.code, field="line_no") from None
    by_id = {p["id"]: p for p in pairs}
    return rest, [by_id[i] for i in gone]


@dataclass
class LinePlan:
    account: dict
    statement: dict
    line: dict
    kind: str
    side: str
    to_account: dict | None
    party_row: dict | None
    memo_text: str
    filled: list[dict]
    signed: Decimal       # the rest of the line: what this entry books
    absolute: Decimal
    gone: list[dict] = field(default_factory=list)   # pairs of the engine that give way to the entry


def _proposal_filled(ctx: Ctx, inp: PostLineEntry, line: dict) -> tuple[dict | None, list[dict]]:
    found = rule_match.propose(ctx, line)
    if not isinstance(found, dict):
        return None, []
    out: dict = {}
    filled: list[dict] = []
    rule_name = found.get("rule")
    if isinstance(rule_name, str) and rule_name.strip():
        out["rule"] = rule_name.strip()
    kind = found.get("entry_kind")
    if isinstance(kind, str) and kind in KINDS and inp.entry_kind is None:
        out["entry_kind"] = kind
        filled.append({"field": "entry_kind", "value": kind, "why": "rule",
                       "text": f"{kind}: the rule {out.get('rule', '')} proposes it."})
    account_id = found.get("account_id")
    if isinstance(account_id, str) and account_id and inp.to_account is None:
        acc = _account_by_id(ctx, account_id)
        if acc is not None:
            out["account"] = acc
            label = f"{acc['number']} {acc['name']}"
            filled.append({"field": "to_account", "value": label, "why": "rule",
                           "text": f"{label}: the rule {out.get('rule', '')} proposes it."})
    party_id = found.get("party_id")
    if isinstance(party_id, str) and party_id and inp.party is None:
        party = _party_by_id(ctx, party_id)
        if party is not None:
            out["party"] = party
            filled.append({"field": "party", "value": party["name"], "why": "rule",
                           "text": f"{party['name']}: the rule {out.get('rule', '')} proposes it."})
    memo = found.get("memo")
    if isinstance(memo, str) and memo.strip() and inp.memo is None:
        text = memo.strip()[:200]
        out["memo"] = text
        filled.append({"field": "memo", "value": text, "why": "rule",
                       "text": f"{text}: the rule {out.get('rule', '')} proposes it."})
    if "rule" in out:
        filled.append({"field": "rule", "value": out["rule"], "why": "rule",
                       "text": f"{out['rule']}: the rule that proposes this entry."})
        ordered = [f for f in filled if f["field"] != "rule"] + [f for f in filled if f["field"] == "rule"]
        return out, ordered
    return (out if out else None), filled


def _control_refusal(dst: dict) -> Refusal:
    if dst["account_type"] == "receivable":
        return Refusal(f"{dst['number']} {dst['name']} holds what customers owe; it changes only through "
                       "an invoice or a payment. Name another account.", "control_account")
    return Refusal(f"{dst['number']} {dst['name']} holds what is owed to suppliers; it changes only "
                   "through a bill or a payment. Name another account.", "control_account")


def _refuse_tax_account(ctx: Ctx, dest: dict, bank: dict, line: dict, absolute: Decimal) -> None:
    """A line that pays the tax office is not an expense: the tax report counts only the payments that
    record_tax_payment makes. With the tax app off, no account holds a tax and nothing is refused."""
    try:
        names = call_service(ctx, CALLER, "tax.account_taxes", {"account_id": dest["id"]})["names"]
    except Refusal as err:
        if err.code != "plugin_not_enabled":
            raise
        return
    if not names:
        return
    fields = {"amount": format(absolute, "f"), "date": line["line_date"].isoformat(), "account": bank["number"]}
    if len(names) == 1:
        holds = f"the tax {names[0]}"
        fields = {"tax": names[0], **fields}
    else:
        holds = f"the taxes {', '.join(names[:-1])} and {names[-1]}"
    raise Refusal(f"{dest['number']} holds {holds}. Record this line with record_tax_payment, so the tax report "
                  "counts it, then match it.", "tax_account_line", field="to_account",
                  next_action="record_tax_payment", next_fields=fields)


def _resolve_party_for_payment(ctx: Ctx, said: str | None, side: str,
                               proposal_party: dict | None) -> dict:
    if said is None:
        if proposal_party is not None:
            if (side == "customer" and proposal_party["kind"] == "customer") or \
                    (side == "supplier" and proposal_party["kind"] == "supplier"):
                return proposal_party
        names, choices = _party_choices(ctx)
        if side == "customer":
            raise Refusal("Say which customer paid.", "party_unknown",
                          options=names, field="party", choices=choices)
        raise Refusal("Say which supplier was paid.", "party_unknown",
                      options=names, field="party", choices=choices)
    if side == "customer":
        try:
            return find_customer(ctx, said)
        except Refusal as err:
            if err.code != "customer_unknown":
                raise
            names, choices = _party_choices(ctx)
            raise Refusal(f"I can't find a customer or supplier called '{said}'.", "party_unknown",
                          options=names, field="party",
                          choices=choices) from None
    try:
        return find_supplier(ctx, said)
    except Refusal as err:
        if err.code != "supplier_unknown":
            raise
        names, choices = _party_choices(ctx)
        raise Refusal(f"I can't find a customer or supplier called '{said}'.", "party_unknown",
                      options=names, field="party",
                      choices=choices) from None


def _resolve_to_account(ctx: Ctx, inp: PostLineEntry, proposal: dict, missing_text: str) -> dict:
    if inp.to_account is not None:
        try:
            return find_account(ctx, inp.to_account)
        except Refusal as err:
            err.data["field"] = "to_account"
            raise
    if "account" in proposal:
        return proposal["account"]
    raise Refusal(missing_text, "account_unknown", field="to_account")


def _resolve(ctx: Ctx, inp: PostLineEntry) -> LinePlan:
    account = paying_account(ctx, inp.account, field="account")
    found = _statements_for(ctx, account["id"], inp.statement)
    if not found:
        raise Refusal(f"I can't find statement {inp.statement} for "
                      f"{account['number']} {account['name']}. Import it first?",
                      "statement_unknown", field="statement")
    drafts = [s for s in found if s["status"] == "draft"]
    statement = drafts[0] if drafts else found[0]
    line = _line_by_no(ctx, statement["id"], inp.line_no)
    if line is None:
        raise Refusal(f"Line {inp.line_no} is not on {statement['name']}.", "statement_line_unknown",
                      field="line_no")
    if statement["status"] == "cancelled" or (
            statement["status"] == "reconciled" and not any(
                r.statement == statement["id"] for r in _closings(ctx, account["id"]))):
        raise Refusal(f"{statement['name']} is not open for entries.", "statement_already_reconciled",
                      field="statement")
    signed, gone = _rest_of_line(ctx, account, statement, line)
    if signed == 0:
        raise Refusal(f"Line {inp.line_no} of {statement['name']} is matched already.",
                      "line_already_matched", field="line_no")
    proposal, filled = _proposal_filled(ctx, inp, line)
    if "Read_as" in account:  # the account was read from words: the card says how
        filled = [{"field": "account", "value": f"{account['number']} {account['name']}", "why": "read_as",
                   "text": account["Read_as"]}, *filled]
    proposal = proposal or {}
    kind = inp.entry_kind or proposal.get("entry_kind")
    if kind is None:
        raise Refusal("Say which entry this line makes: an expense, a transfer or a payment.",
                      "entry_kind_needed", field="entry_kind")
    absolute = -signed if signed < 0 else signed
    if kind == "expense" and signed >= 0:
        shown = fmt(absolute, ctx.currency)
        raise Refusal(f"Line {inp.line_no} of {statement['name']} is a deposit of {shown}; an expense "
                      "comes from a withdrawal. Enter a supplier's refund or an expense refund by hand.",
                      "line_direction", field="entry_kind")
    memo_text = (inp.memo.strip()[:200] if inp.memo and inp.memo.strip() else None) or \
        proposal.get("memo") or (line["description"] or "").strip()[:200] or ""
    if kind == "expense":
        dest = _resolve_to_account(ctx, inp, proposal, "Say which expense account this line posts to.")
        try:
            require_bank_or_clearing(dest)
        except Refusal as err:
            if err.code != "account_not_bank":
                raise
        else:
            raise Refusal(f"{dest['number']} {dest['name']} is a bank or clearing account; "
                          "use the transfer kind.", "account_is_bank", field="to_account")
        if dest["account_type"] in CONTROL_TYPES:
            err = _control_refusal(dest)
            err.data["field"] = "to_account"
            raise err
        _refuse_tax_account(ctx, dest, account, line, absolute)
        return LinePlan(account, statement, line, kind, "out", dest, None, memo_text, filled,
                        signed, absolute, gone)
    if kind == "transfer":
        other = _resolve_to_account(ctx, inp, proposal, "Say which bank account this line moves to.")
        if other["id"] == account["id"]:
            raise Refusal(f"{account['number']} {account['name']} is the statement's own account; the money "
                          "already sits there. Name the other bank account this line moves to.",
                          "same_account", field="to_account")
        try:
            require_bank_or_clearing(other)
        except Refusal as err:
            err.data["field"] = "to_account"
            raise
        side = "out" if signed < 0 else "in"
        return LinePlan(account, statement, line, kind, side, other, None, memo_text, filled,
                        signed, absolute, gone)
    side = "customer" if signed >= 0 else "supplier"
    party = _resolve_party_for_payment(ctx, inp.party, side, proposal.get("party"))
    return LinePlan(account, statement, line, kind, side, None, party, memo_text, filled,
                    signed, absolute, gone)


def _money(value: Decimal, currency: str) -> dict:
    return {"value": format(value, "f"), "currency": currency}


def _service_input(ctx: Ctx, plan: LinePlan) -> tuple[str, str, dict]:
    """The owner's preview and make services with the input both take: ids from this resolution, the line's
    date and absolute amount, and the reference or memo the line carries."""
    when = plan.line["line_date"].isoformat()
    if plan.kind == "expense":
        amount = _money(plan.absolute, ctx.currency)
        arg = {"date": when, "memo": plan.memo_text,
               "lines": [{"account_id": plan.to_account["id"], "debit": amount, "credit": None},
                         {"account_id": plan.account["id"], "debit": None, "credit": amount}]}
        return JOURNAL_PREVIEW, JOURNAL_MAKE, arg
    if plan.kind == "transfer":
        if plan.side == "out":
            source, dest = plan.account, plan.to_account
        else:
            source, dest = plan.to_account, plan.account
        arg = {"source_id": source["id"], "destination_id": dest["id"],
               "amount": _money(plan.absolute, ctx.currency), "date": when, "memo": plan.memo_text}
        return TRANSFER_PREVIEW, TRANSFER_MAKE, arg
    if plan.side == "customer":
        arg = {"customer_id": plan.party_row["id"], "amount": _money(plan.absolute, ctx.currency),
               "date": when, "account_id": plan.account["id"], "mode": "oldest_first",
               "method": "bank", "reference": (plan.line.get("reference") or "")[:140]}
        return CUSTOMER_PREVIEW, CUSTOMER_MAKE, arg
    arg = {"supplier_id": plan.party_row["id"], "account_id": plan.account["id"],
           "amount": _money(plan.absolute, ctx.currency), "date": when,
           "reference": (plan.line.get("description") or "").strip()[:140]}
    return SUPPLIER_PREVIEW, SUPPLIER_MAKE, arg


def _book_lines(service_lines: list) -> list[tuple[str, str, str, Decimal]]:
    rows = []
    for ln in service_lines:
        debit, credit = to_decimal(ln["debit"]), to_decimal(ln["credit"])
        if debit:
            rows.append((ln["account_number"], ln["account_name"], "debit", debit))
        else:
            rows.append((ln["account_number"], ln["account_name"], "credit", credit))
    return rows


def _repeat_of(ctx: Ctx, plan: LinePlan) -> str | None:
    """The stored line this line may repeat, if any.

    The same test as the imports, over every statement of the account, any
    status, but never the line itself. A warning only: two like lines may
    still be two real bank lines.
    """
    stored = repeats.stored_lines(ctx, plan.account["id"],
                                  plan.line["line_date"], plan.line["line_date"])
    for cand in stored:
        if cand.id == plan.line["id"]:
            continue
        if repeats.may_repeat(plan.line["line_date"], to_decimal(plan.line["amount"]), plan.line["description"],
                              cand.day, cand.amount, cand.text):
            return f"{cand.name} line {cand.line_no}"
    return None


def _digest_text(ctx: Ctx, plan: LinePlan, service_out: dict, repeat_of: str | None) -> str:
    body = {"account": plan.account["id"], "statement": plan.statement["id"],
            "line": plan.line["id"], "amount": format(plan.signed, "f"), "currency": ctx.currency,
            "line_amount": format(to_decimal(plan.line["amount"]), "f"),
            "gives_way": sorted(p["id"] for p in plan.gone),
            "kind": plan.kind, "to_account": plan.to_account["id"] if plan.to_account else None,
            "party": plan.party_row["id"] if plan.party_row else None, "memo": plan.memo_text,
            "repeat_of": repeat_of, "service": service_out}
    return json.dumps(body, sort_keys=True, default=str)


def preview_post_line_entry(ctx: Ctx, inp: PostLineEntry) -> Preview:
    plan = _resolve(ctx, inp)
    preview_name, _, arg = _service_input(ctx, plan)
    out = call_service(ctx, CALLER, preview_name, arg)
    repeat_of = _repeat_of(ctx, plan)
    sh = Shown(ctx.currency)
    if repeat_of is not None:
        sh.warning(f"Line {plan.line['line_no']} of {plan.statement['name']} may repeat "
                   f"{repeat_of}. Post it only if it is a separate bank line.")
    for entry in plan.filled:
        sh.filled(entry["field"], entry["value"], entry["why"], entry["text"])
    whole = to_decimal(plan.line["amount"])
    if plan.gone:
        taken = sum((to_decimal(p["allocated_amount"]) for p in plan.gone), Decimal(0))
        many = len(plan.gone) > 1
        sh.warning(f"Line {plan.line['line_no']} of {plan.statement['name']} is paired with "
                   f"{'books lines' if many else 'a books line'} of {sh.amount(taken)} by the engine. "
                   f"{'Those pairs give' if many else 'That pair gives'} way to this entry.")
    if plan.signed != whole:
        sh.warning(f"Line {plan.line['line_no']} of {plan.statement['name']} is {sh.amount(whole)}; part of it "
                   f"is paired already. This entry books the rest, {sh.amount(plan.signed)}.")
    if plan.kind in ("expense", "transfer"):
        sh.line("Line amount", sh.amount(plan.signed))
        sh.line("Posted", sh.amount(plan.absolute))
        if plan.kind == "expense":
            show_budget_rows(sh, out.get("budget_rows", ()))
    else:
        for row in out["card_rows"]:
            for found in FIGURE_IN_WORDS.findall(row["value"]):
                sh.amount(found)
            sh.line(row["label"], row["value"])
        repeats = out.get("possible_repeats") or []
        if repeats:
            sh.warning(f"Possible repeat payments: {', '.join(repeats)}.")
    for number, name, side, amount in _book_lines(out["lines"]):
        sh.book(f"{number} {name}: {side} {sh.amount(amount)} {ctx.currency}")
    sh.title("Post a bank line entry")
    # a withdrawal line (an expense, a transfer out, a supplier payment) takes money out: that card asks
    policy = "ask" if plan.kind == "expense" and out.get("budget_asks") else None
    return Preview(sh.card(), state_token(_digest_text(ctx, plan, out, repeat_of)),
                   needs=ApprovalNeeds(amount=plan.absolute),
                   policy_class="money_out" if plan.signed < 0 else policy)


def read_set_post_line_entry(ctx: Ctx, inp: PostLineEntry) -> list[tuple[str, str]]:
    plan = _resolve(ctx, inp)
    preview_name, _, arg = _service_input(ctx, plan)
    out = call_service(ctx, CALLER, preview_name, arg)
    rows = [("company", ctx.company_id), ("bank_statement", plan.statement["id"]),
            ("bank_statement_line", plan.line["id"]), ("account", plan.account["id"])]
    rows.extend(("bank_line_link", p["id"]) for p in _pairs_of(ctx, plan.line["id"]))
    if plan.to_account is not None:
        rows.append(("account", plan.to_account["id"]))
    if plan.party_row is not None:
        rows.append(("party", plan.party_row["id"]))
    for entry in out.get("read_set", []):
        if isinstance(entry, dict):
            rows.append((entry["table"], entry["key"]))
        else:
            rows.append((entry[0], entry[1]))
    return list(dict.fromkeys(rows))


def link_statement_line(ctx: Ctx, line: dict, *, statement_name: str, posting_id: str,
                        books_line_no: int, allocated_amount: Decimal,
                        clearance_date, pair_kind: str = "entry") -> None:
    """Bind one statement line to one posting line: the link row, then the line matched. The update only
    matches an unmatched line, so a line matched twice refuses instead of linking twice."""
    ctx.conn.execute(t.link.insert().values(
        id=new_id(), company_id=ctx.company_id, statement_line_id=line["id"],
        currency=ctx.currency, posting_id=posting_id, books_line_no=books_line_no,
        allocated_amount=allocated_amount, clearance_date=clearance_date, pair_kind=pair_kind))
    res = ctx.conn.execute(t.statement_line.update().where(
        t.statement_line.c.id == line["id"],
        t.statement_line.c.status == "unmatched").values(status="matched"))
    if res.rowcount != 1:
        raise Refusal(f"Line {line['line_no']} of {statement_name} is matched already.",
                      "line_already_matched")


def _give_way(ctx: Ctx, plan: LinePlan) -> None:
    """Take away the pairs of the engine that the entry replaces, and open the line for its own pair. A pair that
    is gone already (another approval was first) refuses, so the line is never booked twice."""
    if not plan.gone:
        return
    for pair in plan.gone:
        res = ctx.conn.execute(t.link.delete().where(
            t.link.c.id == pair["id"], t.link.c.statement_line_id == plan.line["id"]))
        if res.rowcount != 1:
            raise Refusal(f"Line {plan.line['line_no']} of {plan.statement['name']} changed since the card was "
                          "made. Ask for the card again.", "line_changed")
    ctx.conn.execute(t.statement_line.update().where(
        t.statement_line.c.id == plan.line["id"], t.statement_line.c.status == "matched").values(
        status="unmatched"))


def _bank_books_line_no(ctx: Ctx, posting_id: str, plan: LinePlan) -> int:
    rows = ctx.conn.execute(select(m.ledger_entry).where(
        m.ledger_entry.c.posting_id == posting_id,
        m.ledger_entry.c.account_id == plan.account["id"]).order_by(
        m.ledger_entry.c.line_no)).mappings().all()
    if len(rows) != 1:
        raise Refusal("The entry's bank line cannot be linked; nothing was saved.", "link_failed")
    return dict(rows[0])["line_no"]


def _paid_words(sh: Shown, ctx: Ctx, plan: LinePlan, paid: dict | None) -> tuple[str, list[str]]:
    """What a payment paid, for the answer: each bill or invoice with its amount, and what is still owed. The
    figures come from the payment's own service; `paid` is None for an entry that is no payment."""
    if not paid:
        return "", []
    figures: list[str] = []
    bits = []
    for row in paid.get("allocations") or []:
        number = row.get("bill") or row.get("number")
        amount = sh.amount(row.get("applied") or row.get("amount"), "applied", number)
        bits.append(f"{number} {amount}")
        figures.append(amount)
    text = f" It paid {', '.join(bits)}." if bits else ""
    if paid.get("owed_after") is not None:
        owed = sh.amount(paid["owed_after"], "owed_after", plan.party_row["name"])
        text += f" Still owed to {plan.party_row['name']}: {owed} {ctx.currency}."
        figures.append(owed)
    elif paid.get("unallocated") is not None and to_decimal(paid["unallocated"]) != 0:
        ahead = sh.amount(paid["unallocated"], "owed_after", plan.party_row["name"])
        text += f" {ahead} {ctx.currency} was not matched to an invoice and stands as money ahead."
        figures.append(ahead)
    return text, figures


def _result(ctx: Ctx, number: str, plan: LinePlan, paid: dict | None = None) -> Result:
    sh = Shown(ctx.currency)
    shown = sh.amount(plan.absolute, "amount", number)
    text = (f"Posted {number} for line {plan.line['line_no']} of {plan.statement['name']}: "
            f"{shown} {ctx.currency}. The line is matched.")
    more, figures = _paid_words(sh, ctx, plan, paid)
    return Result(text + more, {"number": number}, [shown, *figures], sh.amounts)


def commit_post_line_entry(ctx: Ctx, inp: PostLineEntry, key: str) -> Result:
    plan = _resolve(ctx, inp)
    preview_name, make_name, arg = _service_input(ctx, plan)
    # a supplier payment's plan holds the bills it will pay and what stays owed; the make answer does not
    paid = call_service(ctx, CALLER, preview_name, arg) if plan.kind == "payment" and plan.side != "customer" else None
    out = call_service(ctx, CALLER, make_name, arg)
    number = out["number"]
    if plan.kind == "payment" and plan.side == "customer":
        paid = out
    if plan.kind == "expense":
        voucher, voucher_id = "journal", number
    elif plan.kind == "transfer":
        voucher, voucher_id = "transfer", number
    elif plan.side == "customer":
        voucher, voucher_id = "sales_payment", out["payment_id"]
    else:
        voucher, voucher_id = "supplier_payment", out["id"]
    posting = ledger.posting_for_voucher(ctx, voucher, voucher_id)
    _give_way(ctx, plan)
    link_statement_line(
        ctx, plan.line, statement_name=plan.statement["name"], posting_id=posting["id"],
        books_line_no=_bank_books_line_no(ctx, posting["id"], plan),
        allocated_amount=plan.signed, clearance_date=plan.line["line_date"])
    audit(ctx, NAME, "bank_statement_line", plan.line["id"], detail={"number": number})
    return _result(ctx, number, plan, paid)


def post_line_entry_by_key(ctx: Ctx, key: str) -> Result | None:
    row = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if row is None:
        return None
    stored = json.loads(row["result_json"])
    return Result(stored.get("text") or "", stored.get("data") or {},
                  stored.get("figures") or [],
                  [Amount(**a) for a in stored.get("amounts") or []])


POST_LINE_ENTRY_CONTRACT = WriteContract(
    NAME, "bank", "write",
    "Post the entry for one unmatched bank statement line: an expense, a transfer, or a payment. "
    "The date and the amount come from the line; name the kind, the other account and the party. "
    "Approval posts the entry and matches the line to it.",
    PostLineEntry, preview=preview_post_line_entry, commit=commit_post_line_entry,
    find_by_operation_key=post_line_entry_by_key, read_set=read_set_post_line_entry,
    moves_money=True, policy_class="routine", amounts=("amount", "applied", "owed_after"))

CONTRACTS = [POST_LINE_ENTRY_CONTRACT]
SERVICES = []

DECLARES = {
    "tool_areas": {NAME: {"area": "bank", "place": 80}},
    "uses": [
        "journal.preview_entry?",
        "journal.make_entry?",
        "transfer.preview_transfer?",
        "transfer.make_transfer?",
        "sales.preview_customer_payment?",
        "sales.make_customer_payment?",
        "core.preview_supplier_payment?",
        "core.make_supplier_payment?",
        "tax.account_taxes?",
    ],
    "approval_amounts": [NAME],
}
