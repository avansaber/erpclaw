"""The owner's posting limit, and the check that lets a routine entry within it post with no card.

The store keeps one routine limit per company, in the books' currency (`policy_limit`). Books with no row have no
limit, so every write asks as before. Only the owner sets the limit, by its own card (`set_policy_limit`), and
anyone who may view the books reads it (`list_policy_limits`).

The check (`within_limit`) answers one question about a card the door has just made: may it post at once? Only
when every condition holds: the company has a limit; the write's class is routine and so is the card's own class;
the card states an approval amount; it names no approvers, no extra right and no group to wait for, and the action
needs no right beyond approve and post; it carries no repeat warning (the same thing posted in the last 30 minutes
always asks for a Yes); and the stated amount, in the books' currency, is at or below the limit.
The door then approves that same card through the one approval path, which rechecks it under its locks as it
rechecks every card. Anything else asks, as today.
"""
from __future__ import annotations

import json
from decimal import Decimal

from pydantic import BeforeValidator, Field, WithJsonSchema
from sqlalchemy import select, update
from sqlalchemy.engine import Connection, Engine
from typing_extensions import Annotated

from . import approval_needs, models as m, repeat_note
from .common import Ctx, Refusal, now
from .contracts import (POLICY_CLASSES, POLICY_ROUTINE, Contract, Input, Preview, Result, Shown, WriteContract,
                        policy_class)
from .db import read_only
from .money import MINOR_UNITS, PLAIN

SET = "set_policy_limit"
LIST = "list_policy_limits"

# The words of a policy post: in the posted answer's text and in the stored outcome. The stored card keeps its own
# footer.
POSTED_WORDS = "Posted within the owner's limit, without a card. Rechecked before saving."
# The mark on the commit's audit row, as its own field of the row's detail.
AUDIT_FIELD = "policy_post"
AUDIT_MARK = "posted within the owner's limit"
OWNER_ONLY_WORDS = "Only the owner may set the posting limit."
# The classes a write may name: shown on the policy page, in this order.
ALWAYS_ASK = tuple(c for c in POLICY_CLASSES if c != POLICY_ROUTINE)


def limit_row(conn: Connection, company_id: str) -> dict | None:
    """The company's limit row, or None when no limit is set."""
    row = conn.execute(select(m.policy_limit).where(m.policy_limit.c.company_id == company_id)).mappings().first()
    return dict(row) if row else None


def locked_limit_row(conn: Connection, company_id: str) -> dict | None:
    """The company's limit row locked for share, or None when no limit is set or the table is absent."""
    from sqlalchemy import inspect

    from .ledger import _for_share

    if not inspect(conn).has_table(m.policy_limit.name):
        return None
    q = select(m.policy_limit).where(m.policy_limit.c.company_id == company_id)
    row = conn.execute(_for_share(conn, q)).mappings().first()
    return dict(row) if row is not None else None


def within_stated(limit: dict | None, needs, currency: str | None) -> bool:
    """Whether a card's stated amount is within a limit row: an amount alone, in the limit's currency,
    finite, not below zero, and at or below the limit."""
    if limit is None or not isinstance(needs, dict) or set(needs) != {"amount"}:
        return False
    if currency != limit["currency"]:
        return False
    try:
        stated = Decimal(needs["amount"])
    except (ArithmeticError, TypeError, ValueError):
        return False
    return stated.is_finite() and stated >= 0 and stated <= Decimal(limit["routine_limit"])


def card_class(contract: Contract, card: dict) -> str:
    """The class a card is read as: the contract's own, unless the contract is routine and the card names its own
    class (a field made it ask). A card's class can make it ask, never let it post."""
    declared = policy_class(contract)
    if declared != POLICY_ROUTINE:
        return declared
    own = card.get("policy_class")
    return own if own in POLICY_CLASSES else POLICY_ROUTINE


def within_limit(engine: Engine, contract: Contract, approval_id: str) -> bool:
    """True when the fresh card may post at once under the owner's limit; False for every card that asks."""
    from . import principals

    with read_only(engine) as conn:
        row = conn.execute(select(m.approval.c.company_id, m.approval.c.card_json, m.approval.c.status).where(
            m.approval.c.id == approval_id)).mappings().first()
        if row is None or row["status"] != "pending":
            return False
        limit = limit_row(conn, row["company_id"])
    if limit is None:
        return False
    card = json.loads(row["card_json"])
    if contract.effect != "write" or card_class(contract, card) != POLICY_ROUTINE:
        return False
    if any(repeat_note.is_repeat_note(w) for w in card.get("warnings") or []):
        return False  # the same thing posted lately: a person must see the warning and say Yes
    needs = card.get(approval_needs.CARD_KEY)
    if tuple(principals.rights_to_approve(contract.name)) != ("approve", "post"):
        return False  # the action needs a right beyond approve and post
    return within_stated(limit, needs, card.get("currency"))


def _owner_or_refuse(ctx: Ctx, person_id: str | None) -> None:
    from . import principals

    owner = principals.owner(ctx.conn)
    if owner["disabled"] or person_id != owner["id"]:
        raise Refusal(OWNER_ONLY_WORDS, "owner_only")


def _plain_amount(value):
    if isinstance(value, (bool, float)) or (isinstance(value, str) and not PLAIN.fullmatch(value.strip())):
        raise ValueError("The limit must be an exact plain number.")
    if isinstance(value, Decimal) and (not value.is_finite() or value.as_tuple().exponent > 0):
        raise ValueError("The limit must be an exact plain number.")
    if Decimal(str(value).strip()) < 0:
        raise ValueError("The limit cannot be below zero.")
    return value


class SetPolicyLimit(Input):
    amount: Annotated[Decimal, BeforeValidator(_plain_amount), WithJsonSchema({"type": "string"})] = Field(
        description="The routine limit in the books' currency as exact decimal text, e.g. 500.00. Routine entries "
                    "at or below it post with no card; 0.00 lets nothing above zero post.")

    def takes_no_date(self, ctx: Ctx) -> bool:
        return True


def _scaled(ctx: Ctx, amount: Decimal) -> Decimal:
    places = MINOR_UNITS.get(ctx.currency, 2)
    if amount != amount.quantize(Decimal(1).scaleb(-places)):
        raise Refusal(f"amount: The limit has more than {places} decimal places for {ctx.currency}.",
                      "invalid_field", field="amount")
    return amount.quantize(Decimal(1).scaleb(-places))


def preview_set_policy_limit(ctx: Ctx, inp: SetPolicyLimit) -> Preview:
    _owner_or_refuse(ctx, ctx.extra.get("preparer_id"))
    amount = _scaled(ctx, inp.amount)
    current = limit_row(ctx.conn, ctx.company_id)
    sh = Shown(ctx.currency)
    sh.title("Set the posting limit")
    sh.line("New limit", f"{sh.amount(amount)} {ctx.currency}")
    if current is None:
        sh.line("Limit now", "No limit is set")
    else:
        sh.line("Limit now", f"{sh.amount(Decimal(current['routine_limit']))} {current['currency']}")
    sh.book("Routine entries within this limit will post with no card. Every other write asks as before.")
    sh.book("Nothing is posted to your books.")
    return Preview(sh.card(), json.dumps([str(amount), current and str(current["routine_limit"])]))


def read_set_set_policy_limit(ctx: Ctx, inp: SetPolicyLimit) -> list[tuple[str, str]]:
    return [("policy_limit", ctx.company_id)]


def commit_set_policy_limit(ctx: Ctx, inp: SetPolicyLimit, key: str) -> Result:
    from . import approvals

    aid = approvals.committing(ctx)
    card = ctx.conn.execute(select(m.approval.c.principal_id, m.approval.c.approved_by).where(
        m.approval.c.id == aid, m.approval.c.company_id == ctx.company_id,
        m.approval.c.contract == SET)).mappings().first() if aid else None
    if card is None:
        raise Refusal(OWNER_ONLY_WORDS, "owner_only")
    _owner_or_refuse(ctx, card["principal_id"])
    _owner_or_refuse(ctx, card["approved_by"])
    amount = _scaled(ctx, inp.amount)
    text_amount = format(amount, "f")
    t = m.policy_limit
    if limit_row(ctx.conn, ctx.company_id) is None:
        ctx.conn.execute(t.insert().values(company_id=ctx.company_id, currency=ctx.currency,
                                           routine_limit=amount, set_by=ctx.actor, set_at=now(),
                                           operation_key=key))
    else:
        ctx.conn.execute(update(t).where(t.c.company_id == ctx.company_id).values(
            routine_limit=amount, set_by=ctx.actor, set_at=now(), operation_key=key))
    sh = Shown(ctx.currency)
    text = (f"The posting limit is now {sh.amount(amount, 'amount')} {ctx.currency}. Routine entries within it "
            "post with no card; every other write asks as before.")
    return Result(text, {"currency": ctx.currency, "routine_limit": text_amount}, amounts=sh.amounts)


def find_set_policy_limit(ctx: Ctx, key: str) -> Result | None:
    o = ctx.conn.execute(select(m.operation_outcome.c.result_json).join(
        m.approval, m.approval.c.id == m.operation_outcome.c.approval_id).where(
        m.operation_outcome.c.key == key, m.operation_outcome.c.company_id == ctx.company_id,
        m.operation_outcome.c.status == "committed", m.approval.c.contract == SET)).scalar_one_or_none()
    if o is None:
        return None
    r = json.loads(o)
    return Result(r.get("text") or "", r.get("data") or {})


class ListPolicyLimits(Input):
    pass


def limits(conn: Connection, company_id: str) -> list[dict]:
    """The company's limit as a list of at most one row, for the read and the policy page."""
    row = limit_row(conn, company_id)
    if row is None:
        return []
    return [{"currency": row["currency"], "routine_limit": format(row["routine_limit"], "f"), "set_by": row["set_by"],
             "set_at": row["set_at"].isoformat()}]


def list_policy_limits(ctx: Ctx, inp: ListPolicyLimits) -> Result:
    rows = limits(ctx.conn, ctx.company_id)
    sh = Shown(ctx.currency)
    if not rows:
        text = "No posting limit is set, so every write asks for approval."
    else:
        row = rows[0]
        text = (f"The posting limit is {sh.amount(Decimal(row['routine_limit']), 'amount')} {row['currency']}. "
                "Routine entries within it post with no card; every other write asks for approval.")
    return Result(text, {"limits": rows, "always_ask": list(ALWAYS_ASK)}, amounts=sh.amounts)


SET_POLICY_LIMIT = WriteContract(
    SET, "core", "write",
    "Set the owner's posting limit: routine entries at or below it post with no card. Only the owner may set it.",
    SetPolicyLimit, preview=preview_set_policy_limit, commit=commit_set_policy_limit,
    find_by_operation_key=find_set_policy_limit, read_set=read_set_set_policy_limit,
    plain="set the posting limit", planned_name="setting the posting limit", amounts=("amount",),
    moves_money=False, no_date_reason={"en": "Setting the posting limit posts nothing."}, policy_class="ask")

LIST_POLICY_LIMITS = Contract(
    LIST, "core", "read", "List the owner's posting limit and the writes that always ask for approval.",
    ListPolicyLimits, run=list_policy_limits, amounts=("amount",),
    plain="list the posting limit", planned_name="listing the posting limit")
