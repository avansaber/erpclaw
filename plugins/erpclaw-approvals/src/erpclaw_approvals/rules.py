"""Approval rules: who approves a money card from which amount.

A rule names a write by its contract name (one whose card states an approval amount), a from amount in the books'
currency, the person who approves, and the person it applies to, or everyone. It holds for every write of the same
kind of document (`kinds`): its card says which, in words. Two cards set and remove a rule; only
a person who may administer users approves them. One read lists the rules for anyone who may view the books. The
rules post nothing.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import masters
from erpclaw_core import models as m
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Amount, ApprovalNeeds, Contract, Input, Preview, Result, Shown, WriteContract
from erpclaw_core.money import MINOR_UNITS

from . import kinds
from .tables import approval_rule

SET = "set_approval_rule"
REMOVE = "remove_approval_rule"
LIST = "list_approval_rules"
BOOK_LINE = "Nothing is posted."
EVERYONE = "Everyone"
# exact decimal text: digits, at most one point, no sign, no exponent, no grouping
_EXACT = re.compile(r"(0|[1-9][0-9]*)(\.[0-9]+)?")
# who approves the rule cards: the persons who may administer users (the owner in the presets)
NEEDS = ApprovalNeeds(rights=("administer_users",))
JOURNALS_LINE = "Journal entries are their own kind. To hold them too, set a rule for journal entries."
JOURNALS_APART = (kinds.EXPENSES, kinds.SUPPLIER_PAYMENTS, kinds.TRANSFERS)  # a journal can move money as these do


def declared_documents() -> set[str]:
    """Every contract name a loaded manifest lists as stating an approval amount: the writes a rule may band."""
    from erpclaw_core.plugins import REGISTRY

    return {name for p in REGISTRY.plugins.values() for name in (p.manifest.approval_amounts or [])}


class SetApprovalRule(Input):
    document: str = Field(max_length=100, description=(
        "The write the rule is for, by its action name, e.g. record_bill or create_invoice."))
    from_amount: str = Field(max_length=40, description=(
        "The amount in the books' currency from which the rule holds, as exact decimal text, e.g. 1000.00."))
    approver: str = Field(max_length=100, description="The person who approves those cards, as the owner said.")
    applies_to: str | None = Field(default=None, max_length=100, description=(
        "The person whose cards the rule is for, only if the owner named one; leave it out for everyone."))

    def takes_no_date(self, ctx: Ctx) -> bool:
        """A rule posts nothing, so it takes no posting date."""
        return True


class RemoveApprovalRule(Input):
    document: str = Field(max_length=100, description="The write the rule is for, by its action name.")
    from_amount: str = Field(max_length=40, description="The rule's from amount, as exact decimal text.")
    applies_to: str | None = Field(default=None, max_length=100, description=(
        "The person the rule is for, only if it is for one person; leave it out for a rule for everyone."))

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Removing a rule posts nothing, so it takes no posting date."""
        return True


class ListApprovalRules(Input):
    document: str | None = Field(default=None, max_length=100, description=(
        "Only the rules for this write, by its action name, if the owner asked about one."))


@dataclass(frozen=True)
class RulePlan:
    document: str
    from_amount: Decimal
    from_text: str
    approver: dict
    applies_to: dict | None
    rule_id: str | None  # the rule a removal takes away
    read_set: tuple


def _amount(ctx: Ctx, said: str) -> tuple[Decimal, str]:
    """The from amount at the books' currency scale, with its stored text."""
    text = (said or "").strip()
    places = MINOR_UNITS.get(ctx.currency, 2)
    if not _EXACT.fullmatch(text):
        raise Refusal(f"The from amount must be a plain amount in {ctx.currency} at or above zero, e.g. 1000.00.",
                      "bad_amount", field="from_amount")
    value = Decimal(text)
    exp = Decimal(1).scaleb(-places)
    if value != value.quantize(exp):
        raise Refusal(f"The from amount has more than {places} decimal places for {ctx.currency}.",
                      "bad_amount", field="from_amount")
    value = value.quantize(exp)
    return value, format(value, "f")


def _document(said: str) -> str:
    document = (said or "").strip()
    if document not in declared_documents():
        raise Refusal(f"{document or 'That'} is not a write an approval rule can name: name one whose card states "
                      "an amount, such as record_bill or create_invoice.", "bad_document", field="document")
    return document


def _approver(ctx: Ctx, said: str) -> dict:
    try:
        return masters.find_person(ctx, said)
    except Refusal as error:
        text = error.message if error.code == "person_ambiguous" else (
            f"I can't find an approver called '{said}' among the people of this company.")
        raise Refusal(text, "approver_unknown", options=error.options, field="approver",
                      choices=error.data.get("choices")) from None


def _applies_to(ctx: Ctx, said: str | None) -> dict | None:
    if not (said or "").strip():
        return None
    try:
        return masters.find_person(ctx, said)
    except Refusal as error:
        error.data["field"] = "applies_to"
        raise


def _rules(ctx: Ctx, document: str | None = None, documents: set[str] | None = None) -> list[dict]:
    """The company's rules, each with its persons' names, for one document or for these documents when named."""
    r = approval_rule
    q = select(r).where(r.c.company_id == ctx.company_id)
    if document is not None:
        q = q.where(r.c.document == document)
    if documents is not None:
        q = q.where(r.c.document.in_(sorted(documents)))
    rows = [dict(x) for x in ctx.conn.execute(q).mappings()]
    ids = {x["approver_id"] for x in rows} | {x["applies_to_id"] for x in rows if x["applies_to_id"]}
    names = dict(ctx.conn.execute(select(m.principal.c.id, m.principal.c.name).where(
        m.principal.c.id.in_(ids))).all()) if ids else {}
    for x in rows:
        x["approver"] = names.get(x["approver_id"], "")
        x["applies_to"] = names.get(x["applies_to_id"], "") if x["applies_to_id"] else ""
    return sorted(rows, key=lambda x: (x["document"], Decimal(x["from_amount"]), x["approver"], x["applies_to"]))


def _label(sh: Shown, ctx: Ctx, rule: dict, what: str | None = None) -> str:
    """One rule in words: "record_bill from 1,000.00 USD: Lisa, for everyone"."""
    shown = sh.amount(Decimal(rule["from_amount"]), what, rule["document"]) if what else sh.amount(
        Decimal(rule["from_amount"]))
    return (f"{rule['document']} from {shown} {ctx.currency}: {rule['approver']}, "
            f"for {rule['applies_to'] or 'everyone'}")


def _person_name(person: dict | None) -> str:
    return EVERYONE if person is None else person["name"]


def _plan_set(ctx: Ctx, inp: SetApprovalRule) -> RulePlan:
    document = _document(inp.document)
    value, text = _amount(ctx, inp.from_amount)
    approver = _approver(ctx, inp.approver)
    applies_to = _applies_to(ctx, inp.applies_to)
    if applies_to is not None and applies_to["id"] == approver["id"]:
        raise Refusal(f"{approver['name']} cannot approve the cards of a rule that applies to {approver['name']}.",
                      "approver_same", field="approver")
    rules = _rules(ctx, documents=kinds.siblings(document))  # the rules for the same kind of document
    target = applies_to["id"] if applies_to is not None else ""
    same = [x for x in rules if x["from_amount"] == text and x["applies_to_id"] == target]
    if same:
        whom = applies_to["name"] if applies_to is not None else "everyone"
        shown = f"{Shown(ctx.currency).amount(value)} {ctx.currency}"
        if any(x["document"] == document for x in same):
            raise Refusal(f"A rule for {document} from {shown} for {whom} already exists; remove it first to change "
                          "it.", "rule_exists", field="from_amount")
        raise Refusal(f"A rule for {kinds.label(document)} from {shown} for {whom} already exists, named "
                      f"{same[0]['document']}; remove it first to change it.", "rule_exists", field="from_amount")
    bound = sorted({("company", ctx.company_id), *((approval_rule.name, x["id"]) for x in rules)})
    return RulePlan(document, value, text, approver, applies_to, None, tuple(bound))


def _plan_remove(ctx: Ctx, inp: RemoveApprovalRule) -> RulePlan:
    document = (inp.document or "").strip()
    value, text = _amount(ctx, inp.from_amount)
    said = (inp.applies_to or "").strip()
    rules = _rules(ctx, document)
    found = [x for x in rules if x["from_amount"] == text and (
        masters.normalise_name(x["applies_to"]) == masters.normalise_name(said) if said else not x["applies_to_id"])]
    if len(found) != 1:
        sh = Shown(ctx.currency)
        labels = [_label(sh, ctx, x).replace(f" {ctx.currency}:", ":") for x in rules]
        whom = said or "everyone"
        raise Refusal(f"No approval rule for {document or 'that write'} starts at {sh.amount(value)} "
                      f"{ctx.currency} for {whom}; nothing was removed.", "no_rule", options=labels,
                      field="from_amount", choices=[{"label": x, "ref": x} for x in labels])
    rule = found[0]
    approver = {"id": rule["approver_id"], "name": rule["approver"]}
    applies_to = {"id": rule["applies_to_id"], "name": rule["applies_to"]} if rule["applies_to_id"] else None
    bound = sorted({("company", ctx.company_id), (approval_rule.name, rule["id"])})
    return RulePlan(document, value, text, approver, applies_to, rule["id"], tuple(bound))


def _card(ctx: Ctx, plan: RulePlan, title: str) -> Preview:
    sh = Shown(ctx.currency)
    sh.title(title)
    sh.line("Document", plan.document)
    sh.line("From", f"{sh.amount(plan.from_amount)} {ctx.currency}")
    sh.line("Approver", plan.approver["name"])
    sh.line("Applies to", _person_name(plan.applies_to))
    sh.line("Holds for", kinds.words(plan.document))
    if kinds.own_kind(plan.document) in JOURNALS_APART:
        sh.warning(JOURNALS_LINE)
    sh.book(BOOK_LINE)
    card = sh.card()
    token = hashlib.sha256(json.dumps({"card": card.as_dict(), "rows": plan.read_set, "approver": plan.approver["id"],
                                       "applies_to": plan.applies_to and plan.applies_to["id"]},
                                      sort_keys=True).encode()).hexdigest()
    return Preview(card, token, needs=NEEDS)


def preview_set(ctx: Ctx, inp: SetApprovalRule) -> Preview:
    return _card(ctx, _plan_set(ctx, inp), "Set an approval rule")


def read_set_set(ctx: Ctx, inp: SetApprovalRule) -> list[tuple[str, str]]:
    return list(_plan_set(ctx, inp).read_set)


def preview_remove(ctx: Ctx, inp: RemoveApprovalRule) -> Preview:
    return _card(ctx, _plan_remove(ctx, inp), "Remove an approval rule")


def read_set_remove(ctx: Ctx, inp: RemoveApprovalRule) -> list[tuple[str, str]]:
    return list(_plan_remove(ctx, inp).read_set)


def _result(ctx: Ctx, verb: str, plan: RulePlan) -> Result:
    sh = Shown(ctx.currency)
    rule = {"document": plan.document, "from_amount": plan.from_text, "approver": plan.approver["name"],
            "applies_to": plan.applies_to["name"] if plan.applies_to else ""}
    text = f"{verb} the approval rule: {_label(sh, ctx, rule, 'from_amount')}."
    return Result(text, {**rule, "currency": ctx.currency}, amounts=sh.amounts)


def commit_set(ctx: Ctx, inp: SetApprovalRule, key: str) -> Result:
    plan = _plan_set(ctx, inp)
    rule_id = new_id()
    ctx.conn.execute(approval_rule.insert().values(
        id=rule_id, company_id=ctx.company_id, document=plan.document, from_amount=plan.from_text,
        approver_id=plan.approver["id"], applies_to_id=plan.applies_to["id"] if plan.applies_to else "",
        operation_key=key, created_at=now()))
    audit(ctx, SET, approval_rule.name, rule_id,
          detail={"document": plan.document, "from_amount": plan.from_text, "approver": plan.approver["name"],
                  "applies_to": plan.applies_to["name"] if plan.applies_to else ""})
    return _result(ctx, "Set", plan)


def commit_remove(ctx: Ctx, inp: RemoveApprovalRule, key: str) -> Result:
    plan = _plan_remove(ctx, inp)
    ctx.conn.execute(approval_rule.delete().where(approval_rule.c.id == plan.rule_id,
                                                  approval_rule.c.company_id == ctx.company_id))
    audit(ctx, REMOVE, approval_rule.name, plan.rule_id,
          detail={"document": plan.document, "from_amount": plan.from_text, "approver": plan.approver["name"],
                  "applies_to": plan.applies_to["name"] if plan.applies_to else "", "removed": True})
    return _result(ctx, "Removed", plan)


def _by_key(contract_name: str):
    def find(ctx: Ctx, key: str) -> Result | None:
        """A committed rule card by its operation key, from its stored outcome."""
        row = ctx.conn.execute(select(m.operation_outcome.c.result_json).join(
            m.approval, m.approval.c.id == m.operation_outcome.c.approval_id).where(
            m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id,
            m.operation_outcome.c.status == "committed", m.approval.c.contract == contract_name)).scalar_one_or_none()
        if row is None:
            return None
        result = json.loads(row)
        return Result(result.get("text") or "", result.get("data") or {}, result.get("figures") or [],
                      [Amount(**entry) for entry in result.get("amounts") or []])

    return find


def list_rules(ctx: Ctx, inp: ListApprovalRules) -> Result:
    document = (inp.document or "").strip() or None
    rules = _rules(ctx, document)
    sh = Shown(ctx.currency)
    if not rules:
        where = f" for {document}" if document else ""
        text = f"No approval rule is set{where}, so anyone who may approve a card still may."
    else:
        count = f"{len(rules)} approval rule{'s' if len(rules) != 1 else ''}"
        text = f"{count}: " + "; ".join(_label(sh, ctx, x, "from_amount") for x in rules) + "."
    data = [{"document": x["document"], "from_amount": x["from_amount"], "approver": x["approver"],
             "applies_to": x["applies_to"]} for x in rules]
    return Result(text, {"rules": data, "currency": ctx.currency}, amounts=sh.amounts)


SET_APPROVAL_RULE = WriteContract(
    SET, "approvals", "write",
    "Set an approval rule: cards of one write, and of every write that makes the same kind of document (a rule for "
    "create_invoice also holds an invoice from a quote), at or above an amount wait for a named approver (or a "
    "higher rule's approver, or the owner); for everyone or for one person's cards.",
    SetApprovalRule, preview=preview_set, commit=commit_set, read_set=read_set_set,
    find_by_operation_key=_by_key(SET), amounts=("from_amount",), moves_money=False, policy_class="ask",
    no_date_reason={"en": "setting an approval rule posts nothing; it names who approves later cards."})

REMOVE_APPROVAL_RULE = WriteContract(
    REMOVE, "approvals", "write",
    "Remove an approval rule, named by its write, its from amount and the person it applies to (none for everyone).",
    RemoveApprovalRule, preview=preview_remove, commit=commit_remove, read_set=read_set_remove,
    find_by_operation_key=_by_key(REMOVE), amounts=("from_amount",), moves_money=False, policy_class="deletion",
    no_date_reason={"en": "removing an approval rule posts nothing; later cards follow the rules left."})

LIST_APPROVAL_RULES = Contract(
    LIST, "approvals", "read",
    "List the approval rules: for each write, the amount from which its cards wait for a named approver, and whom "
    "each rule applies to.",
    ListApprovalRules, run=list_rules, amounts=("from_amount",))

CONTRACTS = [SET_APPROVAL_RULE, REMOVE_APPROVAL_RULE, LIST_APPROVAL_RULES]
