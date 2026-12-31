"""The filler of the approval_rules slot: the approver group of a card's stated amount.

The rules that hold a card are the rules of each write whose kind of document the card's write makes (`kinds`: a rule
for create_invoice holds an invoice made from a quote too). Each such write's rules give a group as one write's rules
always did: the band is its rule with the highest from amount at or below the card's amount, the preparer's own rules
first, then the rules for everyone; the group is the band's approver and every higher band's approver of the same
rules, plus the owner, less the preparer and any disabled person. A card that more than one write's rules hold may be
approved only by a person whom every one of those groups allows, so no rule holds it less strictly than it held its
own write alone. With nobody in all of them (the owner is in each unless the owner prepared it), the group of the
rule for the card's own write, else of the rule with the highest from amount: never nobody. With no band, or nobody
left, the answer is None and the card follows today's rule. The stated amount is already in the
books' currency.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from erpclaw_core import principals
from erpclaw_core import models as m
from erpclaw_core.common import Ctx
from erpclaw_core.contracts import CARD_VALUE_MAX, Shown

from . import kinds
from .tables import approval_rule

OWNER_WORDS = "the owner"


def _band(rules: list[dict], amount: Decimal) -> tuple[dict, list[dict]] | None:
    """The band for the amount among these rules and the rules above it, lowest first; None below every rule."""
    reached = [r for r in rules if r["from"] <= amount]
    if not reached:
        return None
    band = max(reached, key=lambda r: r["from"])
    return band, sorted((r for r in rules if r["from"] > band["from"]), key=lambda r: r["from"])


def _group(rows: list[dict], amount: Decimal, preparer_id: str, owner: dict,
           persons: dict) -> tuple[list[str], dict] | None:
    """One write's rules: the persons its band allows, in order, with the band; None with no band or nobody."""
    found = None
    for rules in ([x for x in rows if x["applies_to_id"] == preparer_id], [x for x in rows if not x["applies_to_id"]]):
        found = _band(rules, amount)
        if found is not None:
            break
    if found is None:
        return None
    band, higher = found
    group: list[str] = []
    for pid in [band["approver_id"], *(x["approver_id"] for x in higher), owner["id"]]:
        person = persons.get(pid)
        if person is None or person["disabled"] or pid == preparer_id or pid in group:
            continue
        group.append(pid)
    return (group, band) if group else None


def approver_group(ctx: Ctx, contract_name: str, amount_text: str, currency: str,
                   preparer_id: str) -> tuple[list[str], str] | None:
    """The persons who may approve a card of this write and amount, with the words that name them, or None."""
    try:
        amount = Decimal(amount_text)
    except (InvalidOperation, TypeError):
        return None
    r = approval_rule
    rows = [dict(x) for x in ctx.conn.execute(
        select(r.c.document, r.c.from_amount, r.c.approver_id, r.c.applies_to_id).where(
            r.c.company_id == ctx.company_id, r.c.document.in_(sorted(kinds.rule_documents(contract_name))))
    ).mappings()]
    if not rows:
        return None
    for x in rows:
        x["from"] = Decimal(x["from_amount"])
    owner = principals.owner(ctx.conn)
    ids = {owner["id"], *(x["approver_id"] for x in rows)}
    persons = {p["id"]: p for p in ctx.conn.execute(select(m.principal.c.id, m.principal.c.name, m.principal.c.disabled)
                                                     .where(m.principal.c.id.in_(sorted(ids)))).mappings()}
    groups = [found for document in sorted({x["document"] for x in rows})
              if (found := _group([x for x in rows if x["document"] == document], amount, preparer_id, owner,
                                  persons)) is not None]
    if not groups:
        return None
    groups.sort(key=lambda g: (-g[1]["from"], g[1]["document"]))  # the strictest band first
    group = [pid for pid in groups[0][0] if all(pid in other for other, _ in groups[1:])]
    if group:
        first = group[0]
        band = next((b for g, b in groups if g[0] == first), groups[0][1])
    else:  # nobody in every group (the owner prepared it): the group of this write's own rule, else the strictest
        group, band = next((g for g in groups if g[1]["document"] == contract_name), groups[0])
        group = list(group)
        first = group[0]
    who = OWNER_WORDS if first == owner["id"] else persons[first]["name"]
    words = f"{who} ({kinds.label(band['document'])} from {Shown(currency).amount(band['from'])})"
    if len(words) > CARD_VALUE_MAX:
        words = f"{who[:100]} ({band['document']} from {Shown(currency).amount(band['from'])})"[:CARD_VALUE_MAX]
    return group, words
