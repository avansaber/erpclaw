"""A bank line's proposed entry, from the matching rule.

The company's switched-on rules run in priority order; the first whose
conditions all meet the line proposes its entry. The direction meets a
deposit or a withdrawal, the bounds meet the line's absolute amount, and
the text meets the bank's line description. The rule's party is the
proposal's; a statement line holds no party of its own.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from erpclaw_core.common import Ctx
from erpclaw_core.money import to_decimal
from erpclaw_core.textkey import text_key

from . import tables as t

READ_LIMIT = 500


def _norm(text: str) -> str:
    """The shape text conditions meet in: the stored text key, each run of
    whitespace as one space, so case and space runs do not count."""
    return " ".join((text_key(text) or "").split())


def _meets_text(rule_match: str, rule_text: str | None, description: str) -> bool:
    """Whether the description meets the rule's text condition. Empty means
    no test. Holds and lacks ignore case and space runs; a pattern searches
    at most the first five hundred characters."""
    if rule_text is None or not rule_text.strip():
        return True
    if rule_match == "regex":
        try:
            return re.search(rule_text, (description or "")[:READ_LIMIT]) is not None
        except re.error:
            return False
    want = _norm(rule_text)
    have = _norm(description or "")
    if rule_match == "not_contains":
        return want not in have
    return want in have


def _meets_direction(direction: str, amount: Decimal) -> bool:
    """Deposits meet in, withdrawals meet out, either meets any."""
    if direction == "any":
        return True
    if direction == "in":
        return amount > 0
    return amount < 0


def _meets_bounds(rule: dict, absolute: Decimal) -> bool:
    """The absolute amount within the rule's bounds, when set."""
    low = rule.get("min_amount")
    high = rule.get("max_amount")
    try:
        if low is not None and absolute < Decimal(low):
            return False
        if high is not None and absolute > Decimal(high):
            return False
    except (InvalidOperation, ValueError, TypeError):
        return False
    return True


def _rules(ctx: Ctx) -> list[dict]:
    """The company's switched-on rules in priority order."""
    rows = ctx.conn.execute(select(t.rule).where(
        t.rule.c.company_id == ctx.company_id, t.rule.c.active.is_(True)).order_by(
        t.rule.c.priority)).mappings().all()
    return [dict(r) for r in rows]


def propose(ctx: Ctx, line: dict) -> dict | None:
    """The proposal for a statement line's row, or nothing when no rule fits.

    The answer holds the rule's name with the entry it proposes: the kind,
    the account and party ids, and the memo.
    """
    try:
        amount = to_decimal(line.get("amount", 0))
    except Exception:  # noqa: BLE001 - an unreadable amount meets no rule
        return None
    absolute = -amount if amount < 0 else amount
    description = line.get("description") or ""
    for rule in _rules(ctx):
        if not _meets_direction(rule.get("direction", "any"), amount):
            continue
        if not _meets_bounds(rule, absolute):
            continue
        if not _meets_text(rule.get("text_match", "contains"), rule.get("text"), description):
            continue
        memo = rule.get("memo") or ""
        return {"rule": rule["name"], "entry_kind": rule["entry_kind"],
                "account_id": rule.get("account_id"), "party_id": rule.get("party_id"),
                "memo": memo if memo.strip() else None}
    return None
