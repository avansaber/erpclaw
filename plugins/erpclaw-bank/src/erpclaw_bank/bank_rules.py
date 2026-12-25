"""Bank rules: name a kind of statement line and the entry it usually makes.

One rule holds its conditions (a text match on the bank's line description,
an amount range on the line's absolute amount, a direction) with the entry
it proposes (a kind, an account, a party, a memo). Rules propose only: the
entry posts solely through its own approved card. Adding and changing a
rule posts nothing.
"""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.accounts import find_account
from erpclaw_core.common import Ctx, Refusal, audit, new_id, now
from erpclaw_core.contracts import Contract, Input, Preview, Result, Shown, WriteContract, state_token
from erpclaw_core.masters import customers, find_customer, find_supplier, only_similar, similar_refusal, suppliers
from erpclaw_core.previews import require_bank_or_clearing
from erpclaw_core.text import same_text

from . import tables as t
from .line_entry import CONTROL_TYPES, _control_refusal, _party_choices

TEXT_LIMIT = 200
TEXT_INPUT_LIMIT = 1000
MEMO_LIMIT = 200
NAME_LIMIT = 60
BOUND_RE = re.compile(r"^(0|[1-9][0-9]*)(\.[0-9]{1,2})?$")
UNBOUNDED_RE = re.compile(r"\{[0-9]+,\}")
BACKREF_RE = re.compile(r"\\[1-9]")
NAMED_BACKREF = "(?P="

ADD_NAME = "add_bank_rule"
CHANGE_NAME = "change_bank_rule"
LIST_NAME = "list_bank_rules"


class AddBankRule(Input):
    name: str = Field(min_length=1, max_length=NAME_LIMIT,
                      description="The rule name, one to sixty characters.")
    text_match: Literal["contains", "not_contains", "regex"] = Field(
        default="contains",
        description="How the rule text meets the line description: holds it, lacks it, or matches as a pattern.")
    text: str | None = Field(
        default=None, max_length=TEXT_INPUT_LIMIT,
        description="The words or pattern for the line description, at most two hundred; empty means any text.")
    min_amount: str | None = Field(
        default=None, max_length=40,
        description="The smallest absolute line amount this rule meets, as plain decimal text; empty means no lower bound.")
    max_amount: str | None = Field(
        default=None, max_length=40,
        description="The largest absolute line amount this rule meets, as plain decimal text; empty means no upper bound.")
    direction: Literal["in", "out", "any"] = Field(
        default="any", description="Which lines meet: deposits, withdrawals, or either.")
    party: str | None = Field(
        default=None, max_length=200,
        description="A customer or supplier name for the proposed entry; empty means none.")
    entry_kind: Literal["expense", "transfer", "payment"] = Field(
        description="The entry this rule proposes: an expense, a transfer, or a payment.")
    account: str | None = Field(
        default=None, max_length=200,
        description="The proposed account, by number or name; a payment takes none.")
    memo: str | None = Field(
        default=None, max_length=MEMO_LIMIT,
        description="A short note stored on the proposed entry; empty means none.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Adding a rule posts nothing, so it takes no date."""
        return True


class ChangeBankRule(Input):
    rule: str = Field(min_length=1, max_length=NAME_LIMIT,
                      description="The rule to change, by its name.")
    text_match: Literal["contains", "not_contains", "regex"] | None = Field(
        default=None, description="How the rule text meets the line description.")
    text: str | None = Field(
        default=None, max_length=TEXT_INPUT_LIMIT,
        description="The words or pattern for the line description; empty clears it.")
    min_amount: str | None = Field(
        default=None, max_length=40,
        description="The smallest absolute line amount; empty clears it.")
    max_amount: str | None = Field(
        default=None, max_length=40,
        description="The largest absolute line amount; empty clears it.")
    direction: Literal["in", "out", "any"] | None = Field(
        default=None, description="Which lines meet: deposits, withdrawals, or either.")
    party: str | None = Field(
        default=None, max_length=200,
        description="A customer or supplier name; empty clears it.")
    entry_kind: Literal["expense", "transfer", "payment"] | None = Field(
        default=None, description="The entry this rule proposes.")
    account: str | None = Field(
        default=None, max_length=200,
        description="The proposed account, by number or name; empty clears it.")
    memo: str | None = Field(
        default=None, max_length=MEMO_LIMIT,
        description="A short note; empty clears it.")
    active: bool | None = Field(default=None, description="False switches the rule off; true switches it on.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        """Changing a rule posts nothing, so it takes no date."""
        return True


class ListBankRules(Input):
    active: bool | None = Field(default=None, description="List only switched-on rules, or only switched-off ones.")


def _in_class(pattern: str, pos: int) -> bool:
    """Whether position sits inside a [...] group: a ] closes, a [ opens,
    both skipped when escaped. A leading ] right after [ counts as a member,
    as the engine's own patterns read it."""
    in_group = False
    first = False
    escaped = False
    for index, char in enumerate(pattern):
        if index >= pos:
            break
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == "[" and not in_group:
            in_group = True
            first = True
            continue
        if char == "]" and in_group and not first:
            in_group = False
            continue
        first = False
    return in_group


def _escaped_at(pattern: str, pos: int) -> bool:
    """Whether the char at pos carries an odd run of backslashes before it."""
    backslashes = 0
    index = pos - 1
    while index >= 0 and pattern[index] == "\\":
        backslashes += 1
        index -= 1
    return backslashes % 2 == 1


def _has_quantifier_after_group(pattern: str) -> bool:
    """A closing bracket with a repeat sign right after it, outside groups."""
    for index, char in enumerate(pattern):
        if char != ")":
            continue
        if _escaped_at(pattern, index) or _in_class(pattern, index):
            continue
        if index + 1 < len(pattern) and pattern[index + 1] in "*+?{":
            if _escaped_at(pattern, index + 1):
                continue
            return True
    return False


def _has_backref(pattern: str) -> bool:
    """A numeric or named backward link, outside groups and unescaped."""
    for hit in BACKREF_RE.finditer(pattern):
        if not _escaped_at(pattern, hit.start()) and not _in_class(pattern, hit.start()):
            # A double backslash before the digit escapes the link itself.
            if hit.start() > 0 and pattern[hit.start() - 1] == "\\" and _escaped_at(pattern, hit.start() - 1):
                continue
            return True
    start = 0
    while True:
        found = pattern.find(NAMED_BACKREF, start)
        if found < 0:
            break
        if not _escaped_at(pattern, found) and not _in_class(pattern, found):
            return True
        start = found + 1
    found = pattern.find("\\g<")
    if found >= 0 and not _escaped_at(pattern, found) and not _in_class(pattern, found):
        return True
    return False


def _count_unbounded(pattern: str) -> int:
    """The count of open-ended repeats outside groups: * and + signs with
    the {n,} shape. Escaped signs and group members stay out of the count."""
    count = 0
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            index += 2
            continue
        if _in_class(pattern, index):
            index += 1
            continue
        if char in "*+":
            count += 1
            index += 1
            continue
        if char == "{":
            tail = pattern[index:]
            hit = UNBOUNDED_RE.match(tail)
            if hit is not None:
                count += 1
                index += hit.end()
                continue
        index += 1
    return count


def is_unsafe_pattern(pattern: str) -> bool:
    """Whether a pattern may search without a bound: a repeat after a
    group, a backward link, or more than two open-ended repeats."""
    if _has_quantifier_after_group(pattern):
        return True
    if _has_backref(pattern):
        return True
    return _count_unbounded(pattern) > 2


def check_text(text_match: str, text: str | None) -> str | None:
    """The stored text, or the refusal its shape needs. Empty means no test.
    Length first, then the unsafe shapes, then the compile itself, so a
    backward link alone reads as unsafe rather than uncompilable."""
    if text is None:
        return None
    if not text.strip():
        return None
    if len(text) > TEXT_LIMIT:
        raise Refusal(f"That pattern is {len(text)} characters; a rule's pattern holds at most {TEXT_LIMIT}.",
                      "rule_pattern_too_long", field="text")
    if text_match == "regex":
        if is_unsafe_pattern(text):
            raise Refusal("That pattern may search without a bound; keep it plain, without a repeat "
                          "after a group, a backward link, or more than two open-ended repeats.",
                          "rule_pattern_unsafe", field="text")
        try:
            re.compile(text)
        except re.error as exc:
            raise Refusal(f"That pattern does not compile: {exc}.", "rule_pattern_bad",
                          field="text") from None
    return text


def _clean_bound(value: str | None, field: str) -> str | None:
    """A bound as stored, or None when cleared. Plain decimals only, never
    negative, at most two places."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if not BOUND_RE.match(stripped):
        raise Refusal(f"{stripped} is not a plain amount of at most two places.",
                      "bad_amount", field=field)
    return stripped


def _check_range(min_amount: str | None, max_amount: str | None) -> None:
    """Min at most max, naming both when it is above."""
    if min_amount is None or max_amount is None:
        return
    try:
        low, high = Decimal(min_amount), Decimal(max_amount)
    except InvalidOperation:
        raise Refusal(f"{min_amount} or {max_amount} is not a plain amount.",
                      "bad_amount") from None
    if low > high:
        raise Refusal(f"Min {min_amount} is above max {max_amount}.", "bad_rule_range")


def _resolve_party(ctx: Ctx, said: str | None) -> dict | None:
    """The customer or supplier named, or None when none was sent. Empty
    clears. A name that is the same text as a stored one wins across both
    kinds; then each kind's own match. An unknown name refuses with every
    party name as choices."""
    if said is None:
        return None
    stripped = said.strip()
    if not stripped:
        return None
    for row in (*customers(ctx), *suppliers(ctx)):
        if same_text(row["name"], stripped):
            return row
    found: list[dict] = []
    holding: set[str] = set()  # the names that several records of a kind hold
    similar: set[str] = set()  # the names that only come near
    for finder in (find_customer, find_supplier):
        try:
            found.append(finder(ctx, stripped))
        except Refusal as err:
            if err.code.endswith("_ambiguous"):
                (similar if only_similar(err) else holding).update(err.options)
            elif err.code not in ("customer_unknown", "supplier_unknown"):
                raise
    if len(found) == 1 and not holding:  # a name in one kind wins, even beside a similar name of the other
        return found[0]
    asked = sorted({r["name"] for r in found} | holding)  # a part in both kinds is a question
    if not asked and similar:  # only names that come near: the core's question, never a landing
        raise similar_refusal(stripped, sorted(similar), "customer or supplier", "party")
    if asked:
        raise Refusal(f"More than one customer or supplier matches '{stripped}': {', '.join(asked)}. Which one?",
                      "party_ambiguous", options=asked, field="party",
                      choices=[{"label": n, "ref": n} for n in asked])
    names, choices = _party_choices(ctx)
    raise Refusal(f"I can't find a customer or supplier called '{stripped}'.", "party_unknown",
                  options=names, field="party", choices=choices)


def _check_account_suits_kind(ctx: Ctx, kind: str, said: str | None,
                              party_row: dict | None) -> dict | None:
    """The resolved account for a kind, or None for a payment. An expense
    takes a leaf that is neither control nor bank; a transfer takes a bank
    or clearing account; a payment takes no account and takes a party. The
    bank and control checks are the entry path's own."""
    if kind == "payment":
        if said is not None and said.strip():
            raise Refusal("A payment rule takes no account; it names its customer or supplier.",
                          "account_not_needed", field="account")
        if party_row is None:
            names, choices = _party_choices(ctx)
            raise Refusal("A payment rule names its customer or supplier.", "party_unknown",
                          options=names, field="party", choices=choices)
        return None
    if said is None or not said.strip():
        raise Refusal("Say which account this rule proposes.", "account_missing", field="account")
    try:
        account = find_account(ctx, said.strip())
    except Refusal as err:
        err.data["field"] = "account"
        raise
    if account["is_group"]:
        raise Refusal(f"{account['number']} {account['name']} is a group account; name a leaf.",
                      "group_account", field="account")
    if kind == "expense":
        try:
            require_bank_or_clearing(account)
        except Refusal as err:
            if err.code != "account_not_bank":
                raise
        else:
            raise Refusal(f"{account['number']} {account['name']} is a bank or clearing account; "
                          "use the transfer kind.", "account_is_bank", field="account")
        if account["account_type"] in CONTROL_TYPES:
            err = _control_refusal(account)
            err.data["field"] = "account"
            raise err
        return account
    try:
        require_bank_or_clearing(account)
    except Refusal as err:
        err.data["field"] = "account"
        raise
    return account


def _rule_by_name(ctx: Ctx, name: str) -> dict | None:
    """The company's rule whose name is the same text as `name`, without
    regard to case and space runs; None when there is none."""
    for row in _rules_of(ctx):
        if same_text(row["name"], name):
            return row
    return None


def _rules_of(ctx: Ctx) -> list[dict]:
    rows = ctx.conn.execute(select(t.rule).where(
        t.rule.c.company_id == ctx.company_id).order_by(t.rule.c.priority)).mappings().all()
    return [dict(r) for r in rows]


def _next_priority(ctx: Ctx) -> int:
    found = _rules_of(ctx)
    return (max(r["priority"] for r in found) + 1) if found else 1


def _account_by_id(ctx: Ctx, account_id: str | None) -> dict | None:
    if not account_id:
        return None
    row = ctx.conn.execute(select(m.account).where(
        m.account.c.company_id == ctx.company_id, m.account.c.id == account_id)).mappings().first()
    return dict(row) if row is not None else None


def _party_by_id(ctx: Ctx, party_id: str | None) -> dict | None:
    if not party_id:
        return None
    row = ctx.conn.execute(select(m.party).where(
        m.party.c.company_id == ctx.company_id, m.party.c.id == party_id)).mappings().first()
    return dict(row) if row is not None else None


def _committed(ctx: Ctx, key: str) -> Result | None:
    out = ctx.conn.execute(select(m.operation_outcome).where(
        m.operation_outcome.c.key == key,
        m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed")).mappings().first()
    if out is None:
        return None
    saved = json.loads(out["result_json"])
    return Result(saved.get("text") or "", saved.get("data") or {})


def _clean_name(value: str) -> str:
    """A rule name as stored: stripped, never empty."""
    stripped = value.strip()
    if not stripped:
        raise Refusal("What should the rule be called?", "rule_name_missing", field="name")
    return stripped


def _clean_memo(value: str | None) -> str:
    """A memo as stored: stripped, empty when none was sent."""
    if value is None:
        return ""
    stripped = value.strip()
    return stripped[:MEMO_LIMIT] if stripped else ""


def _add_plan(ctx: Ctx, inp: AddBankRule) -> dict:
    """Everything the add card shows and the commit writes, checked."""
    name = _clean_name(inp.name)
    if _rule_by_name(ctx, name) is not None:
        raise Refusal(f"A bank rule called '{name}' already exists.", "bank_rule_exists",
                      field="name")
    text = check_text(inp.text_match, inp.text)
    min_amount = _clean_bound(inp.min_amount, "min_amount")
    max_amount = _clean_bound(inp.max_amount, "max_amount")
    _check_range(min_amount, max_amount)
    party_row = _resolve_party(ctx, inp.party)
    account_row = _check_account_suits_kind(ctx, inp.entry_kind, inp.account, party_row)
    memo = _clean_memo(inp.memo)
    return {"name": name, "text_match": inp.text_match, "text": text,
            "min_amount": min_amount, "max_amount": max_amount,
            "direction": inp.direction, "party_row": party_row,
            "entry_kind": inp.entry_kind, "account_row": account_row, "memo": memo}


def _describe_condition(plan: dict) -> list[tuple[str, str]]:
    """Card rows for a rule's conditions and its proposal."""
    rows: list[tuple[str, str]] = [("Rule", plan["name"])]
    text, match = plan["text"], plan["text_match"]
    if text is None:
        rows.append(("Text", "any text"))
    elif match == "contains":
        rows.append(("Text", f"holds '{text}'"))
    elif match == "not_contains":
        rows.append(("Text", f"lacks '{text}'"))
    else:
        rows.append(("Text", f"matches '{text}'"))
    low, high = plan["min_amount"], plan["max_amount"]
    if low is None and high is None:
        rows.append(("Amount", "any amount"))
    elif low is not None and high is not None:
        rows.append(("Amount", f"{low} to {high}"))
    elif low is not None:
        rows.append(("Amount", f"at least {low}"))
    else:
        rows.append(("Amount", f"at most {high}"))
    direction = plan["direction"]
    rows.append(("Direction", {"in": "deposits", "out": "withdrawals"}.get(direction, "either")))
    party_row = plan["party_row"]
    rows.append(("Party", party_row["name"] if party_row is not None else "none"))
    kind = plan["entry_kind"]
    account_row = plan["account_row"]
    if kind == "payment":
        rows.append(("Proposes", f"payment for {party_row['name']}"))
    else:
        rows.append(("Proposes", f"{kind} to {account_row['number']} {account_row['name']}"))
    if plan["memo"]:
        rows.append(("Memo", plan["memo"]))
    return rows


def preview_add_bank_rule(ctx: Ctx, inp: AddBankRule) -> Preview:
    plan = _add_plan(ctx, inp)
    sh = Shown(ctx.currency)
    for label, value in _describe_condition(plan):
        sh.line(label, value)
    sh.book("Nothing is posted; this only adds the rule.")
    sh.title("Add a bank rule")
    return Preview(sh.card(), state_token(
        plan["name"], plan["text_match"], plan["text"], plan["min_amount"],
        plan["max_amount"], plan["direction"],
        plan["party_row"]["id"] if plan["party_row"] else None,
        plan["entry_kind"],
        plan["account_row"]["id"] if plan["account_row"] else None, plan["memo"]))


def read_set_add_bank_rule(ctx: Ctx, inp: AddBankRule) -> list[tuple[str, str]]:
    plan = _add_plan(ctx, inp)
    rows: list[tuple[str, str]] = [("company", ctx.company_id)]
    rows += [("bank_rule", r["id"]) for r in _rules_of(ctx)]
    if plan["account_row"] is not None:
        rows.append(("account", plan["account_row"]["id"]))
    if plan["party_row"] is not None:
        rows.append(("party", plan["party_row"]["id"]))
    return rows


def commit_add_bank_rule(ctx: Ctx, inp: AddBankRule, key: str) -> Result:
    plan = _add_plan(ctx, inp)
    priority = _next_priority(ctx)
    rid = new_id()
    ctx.conn.execute(t.rule.insert().values(
        id=rid, company_id=ctx.company_id, name=plan["name"], priority=priority,
        active=True, text_match=plan["text_match"], text=plan["text"],
        min_amount=plan["min_amount"], max_amount=plan["max_amount"],
        direction=plan["direction"], entry_kind=plan["entry_kind"],
        account_id=plan["account_row"]["id"] if plan["account_row"] else None,
        party_id=plan["party_row"]["id"] if plan["party_row"] else None,
        memo=plan["memo"], created_at=now()))
    audit(ctx, ADD_NAME, "bank_rule", rid,
          detail={"name": plan["name"], "priority": priority})
    return Result(f"Added rule {plan['name']} with priority {priority}.", {"priority": priority})


def _change_plan(ctx: Ctx, inp: ChangeBankRule) -> dict:
    """The rule with its new values, checked. A field left out keeps its
    value; an empty entry clears an optional condition."""
    name = inp.rule.strip()
    if not name:
        raise Refusal("Which rule should change?", "rule_missing", field="rule")
    stored = _rule_by_name(ctx, name)
    if stored is None:
        raise Refusal(f"I can't find a bank rule called '{name}'.", "bank_rule_unknown",
                      field="rule")
    text_match = inp.text_match if inp.text_match is not None else stored["text_match"]
    if inp.text is None:
        raw_text = stored["text"]
    elif not inp.text.strip():
        raw_text = None
    else:
        raw_text = inp.text
    text = check_text(text_match, raw_text)
    if inp.min_amount is None:
        min_amount = stored["min_amount"]
    elif not inp.min_amount.strip():
        min_amount = None
    else:
        min_amount = _clean_bound(inp.min_amount, "min_amount")
    if inp.max_amount is None:
        max_amount = stored["max_amount"]
    elif not inp.max_amount.strip():
        max_amount = None
    else:
        max_amount = _clean_bound(inp.max_amount, "max_amount")
    _check_range(min_amount, max_amount)
    direction = inp.direction if inp.direction is not None else stored["direction"]
    kind = inp.entry_kind if inp.entry_kind is not None else stored["entry_kind"]
    if inp.party is None:
        party_row = _party_by_id(ctx, stored["party_id"])
    elif not inp.party.strip():
        party_row = None
    else:
        party_row = _resolve_party(ctx, inp.party)
    if inp.account is None:
        kept_account = _account_by_id(ctx, stored["account_id"])
        kept_said = kept_account["number"] if kept_account is not None else None
        # A payment keeps no account; other kinds keep the stored one.
        if kind == "payment":
            account_row = _check_account_suits_kind(ctx, kind, None, party_row)
        elif kept_said is None:
            account_row = _check_account_suits_kind(ctx, kind, None, party_row)
        else:
            account_row = _check_account_suits_kind(ctx, kind, kept_said, party_row)
    elif not inp.account.strip():
        account_row = _check_account_suits_kind(ctx, kind, None, party_row)
    else:
        account_row = _check_account_suits_kind(ctx, kind, inp.account, party_row)
    if inp.memo is None:
        memo = stored["memo"] or ""
    elif not inp.memo.strip():
        memo = ""
    else:
        memo = inp.memo.strip()[:MEMO_LIMIT]
    active = stored["active"] if inp.active is None else bool(inp.active)
    return {"stored": stored, "text_match": text_match, "text": text,
            "min_amount": min_amount, "max_amount": max_amount,
            "direction": direction, "party_row": party_row, "entry_kind": kind,
            "account_row": account_row, "memo": memo, "active": active}


def _change_rows(plan: dict) -> list[tuple[str, str]]:
    """Card rows for a change: the rule with each new value."""
    stored = plan["stored"]
    rows: list[tuple[str, str]] = [("Rule", stored["name"])]
    shown = {"name": stored["name"], "text_match": plan["text_match"], "text": plan["text"],
             "min_amount": plan["min_amount"], "max_amount": plan["max_amount"],
             "direction": plan["direction"], "party_row": plan["party_row"],
             "entry_kind": plan["entry_kind"], "account_row": plan["account_row"],
             "memo": plan["memo"]}
    for label, value in _describe_condition(shown)[1:]:
        rows.append((label, value))
    rows.append(("Active", "yes" if plan["active"] else "no"))
    return rows


def preview_change_bank_rule(ctx: Ctx, inp: ChangeBankRule) -> Preview:
    plan = _change_plan(ctx, inp)
    sh = Shown(ctx.currency)
    for label, value in _change_rows(plan):
        sh.line(label, value)
    sh.book("Nothing is posted; this only changes the rule.")
    sh.title("Change a bank rule")
    stored = plan["stored"]
    return Preview(sh.card(), state_token(
        stored["id"], plan["text_match"], plan["text"], plan["min_amount"],
        plan["max_amount"], plan["direction"],
        plan["party_row"]["id"] if plan["party_row"] else None, plan["entry_kind"],
        plan["account_row"]["id"] if plan["account_row"] else None,
        plan["memo"], plan["active"]))


def read_set_change_bank_rule(ctx: Ctx, inp: ChangeBankRule) -> list[tuple[str, str]]:
    plan = _change_plan(ctx, inp)
    rows: list[tuple[str, str]] = [("company", ctx.company_id),
                                   ("bank_rule", plan["stored"]["id"])]
    if plan["account_row"] is not None:
        rows.append(("account", plan["account_row"]["id"]))
    if plan["party_row"] is not None:
        rows.append(("party", plan["party_row"]["id"]))
    kept_account = plan["stored"]["account_id"]
    if kept_account and all(key != kept_account for table, key in rows if table == "account"):
        rows.append(("account", kept_account))
    kept_party = plan["stored"]["party_id"]
    if kept_party and all(key != kept_party for table, key in rows if table == "party"):
        rows.append(("party", kept_party))
    return rows


def commit_change_bank_rule(ctx: Ctx, inp: ChangeBankRule, key: str) -> Result:
    plan = _change_plan(ctx, inp)
    stored = plan["stored"]
    ctx.conn.execute(t.rule.update().where(
        t.rule.c.company_id == ctx.company_id, t.rule.c.id == stored["id"]).values(
        active=plan["active"], text_match=plan["text_match"], text=plan["text"],
        min_amount=plan["min_amount"], max_amount=plan["max_amount"],
        direction=plan["direction"], entry_kind=plan["entry_kind"],
        account_id=plan["account_row"]["id"] if plan["account_row"] else None,
        party_id=plan["party_row"]["id"] if plan["party_row"] else None,
        memo=plan["memo"]))
    audit(ctx, CHANGE_NAME, "bank_rule", stored["id"],
          detail={"name": stored["name"], "active": plan["active"]})
    word = "on" if plan["active"] else "off"
    return Result(f"Changed rule {stored['name']}; it is {word}.", {"active": plan["active"]})


def run_list_bank_rules(ctx: Ctx, inp: ListBankRules) -> Result:
    found = _rules_of(ctx)
    if inp.active is not None:
        found = [r for r in found if bool(r["active"]) is bool(inp.active)]
    entries: list[dict] = []
    for row in found:
        account = _account_by_id(ctx, row["account_id"])
        party = _party_by_id(ctx, row["party_id"])
        entries.append({
            "name": row["name"], "priority": row["priority"], "active": bool(row["active"]),
            "text_match": row["text_match"], "text": row["text"],
            "min_amount": row["min_amount"], "max_amount": row["max_amount"],
            "direction": row["direction"], "party": party["name"] if party else None,
            "entry_kind": row["entry_kind"],
            "account": account["number"] if account else None,
            "memo": row["memo"] or "",
        })
    if not entries:
        text = "There are no bank rules."
    elif len(entries) == 1:
        text = f"1 bank rule: {entries[0]['name']}."
    else:
        text = f"{len(entries)} bank rules: " + ", ".join(e["name"] for e in entries) + "."
    return Result(text, {"rules": entries})


ADD_BANK_RULE_CONTRACT = WriteContract(
    ADD_NAME, "bank", "write",
    "Add a bank rule: the conditions that name a kind of statement line with the entry it proposes. "
    "Rules propose only; each entry posts through its own card.",
    AddBankRule, preview=preview_add_bank_rule, commit=commit_add_bank_rule,
    find_by_operation_key=_committed, read_set=read_set_add_bank_rule,
    moves_money=False, policy_class="ask", no_date_reason={"en": "adding a rule posts nothing."}, amounts=())

CHANGE_BANK_RULE_CONTRACT = WriteContract(
    CHANGE_NAME, "bank", "write",
    "Change a bank rule or switch it off. A field left out keeps its value; an empty entry clears it.",
    ChangeBankRule, preview=preview_change_bank_rule, commit=commit_change_bank_rule,
    find_by_operation_key=_committed, read_set=read_set_change_bank_rule,
    moves_money=False, policy_class="ask", no_date_reason={"en": "changing a rule posts nothing."}, amounts=())

LIST_BANK_RULES_CONTRACT = Contract(
    LIST_NAME, "bank", "read",
    "List the bank rules in priority order with their conditions and proposals.",
    ListBankRules, run=run_list_bank_rules, amounts=())

CONTRACTS = [ADD_BANK_RULE_CONTRACT, CHANGE_BANK_RULE_CONTRACT, LIST_BANK_RULES_CONTRACT]
SERVICES: list = []

DECLARES = {
    "tool_areas": {
        ADD_NAME: {"area": "bank", "place": 90},
        CHANGE_NAME: {"area": "bank", "place": 100},
        LIST_NAME: {"area": "bank", "place": 110},
    },
}
