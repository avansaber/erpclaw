"""The filler of the approval_rules slot: the approver group of a card's stated amount.

The band of a card is the rule with the highest from amount at or below the card's amount, for its write: the
preparer's own rules first, then the rules for everyone. The group is the band's approver and every higher band's
approver of the same rules, plus the owner, less the preparer and any disabled person. With no band, or nobody left,
the answer is None and the card follows today's rule. The stated amount is already in the books' currency.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from erpclaw_core import masters, principals
from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import CARD_VALUE_MAX, Shown

from .tables import approval_rule

# a write's verb that names the document it makes, left out of the document's words
_MAKING_VERBS = ("record", "create", "submit", "make")
OWNER_WORDS = "the owner"


def document_label(contract_name: str) -> str:
    """The words for a write's documents, from its contract name: "record_bill" gives "bills"."""
    words = contract_name.split("_")
    if len(words) > 1 and words[0] in _MAKING_VERBS:
        words = words[1:]
    last = words[-1]
    if not last.endswith(("s", "ed")):
        words[-1] = masters.regular_plural(last)
    return " ".join(words)


def _band(rules: list[dict], amount: Decimal) -> tuple[dict, list[dict]] | None:
    """The band for the amount among these rules and the rules above it, lowest first; None below every rule."""
    reached = [r for r in rules if r["from"] <= amount]
    if not reached:
        return None
    band = max(reached, key=lambda r: r["from"])
    return band, sorted((r for r in rules if r["from"] > band["from"]), key=lambda r: r["from"])


def approver_group(ctx: Ctx, contract_name: str, amount_text: str, currency: str,
                   preparer_id: str) -> tuple[list[str], str] | None:
    """The persons who may approve a card of this write and amount, with the words that name them, or None."""
    try:
        amount = Decimal(amount_text)
    except (InvalidOperation, TypeError):
        return None
    r = approval_rule
    rows = [dict(x) for x in ctx.conn.execute(select(r.c.from_amount, r.c.approver_id, r.c.applies_to_id).where(
        r.c.company_id == ctx.company_id, r.c.document == contract_name)).mappings()]
    for x in rows:
        x["from"] = Decimal(x["from_amount"])
    found = None
    for rules in ([x for x in rows if x["applies_to_id"] == preparer_id], [x for x in rows if not x["applies_to_id"]]):
        found = _band(rules, amount)
        if found is not None:
            break
    if found is None:
        return None
    band, higher = found
    owner = principals.owner(ctx.conn)
    named = [band["approver_id"], *(x["approver_id"] for x in higher)]
    persons = {p["id"]: p for p in ctx.conn.execute(select(m.principal.c.id, m.principal.c.name, m.principal.c.disabled)
                                                     .where(m.principal.c.id.in_([*named, owner["id"]]))).mappings()}
    group: list[str] = []
    for pid in [*named, owner["id"]]:
        person = persons.get(pid)
        if person is None or person["disabled"] or pid == preparer_id or pid in group:
            continue
        group.append(pid)
    if not group:
        return None
    first = group[0]
    who = OWNER_WORDS if first == owner["id"] else persons[first]["name"]
    words = f"{who} ({document_label(contract_name)} from {Shown(currency).amount(band['from'])})"
    if len(words) > CARD_VALUE_MAX:
        words = f"{who[:100]} ({contract_name} from {Shown(currency).amount(band['from'])})"[:CARD_VALUE_MAX]
    return group, words
