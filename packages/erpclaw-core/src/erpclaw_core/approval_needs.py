"""What a card needs from its approver, beyond the rights of its action.

A preview may state one approval amount, extra rights and one named
approver group. The card keeps the statement under its `needs` key, so the
digest covers it and every re-render carries it. Three places ask one
question: may this person approve this card. They all call `may_approve`
or `check_may_approve` here, so they always agree.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from .common import Ctx, Refusal
from .contracts import CARD_VALUE_MAX, ApprovalNeeds
from .models import PERMISSIONS
from .money import MINOR_UNITS

CARD_KEY = "needs"
SLOT = "approval_rules"


def is_empty(needs: ApprovalNeeds | None) -> bool:
    """True when the preview states nothing beyond today."""
    return needs is None or (needs.amount is None and not needs.rights
                             and not needs.approvers and not needs.waits_for)


def format_amount(amount: Decimal, currency: str) -> str:
    """The amount as stored text, at the currency scale. More places than the
    currency has is a contract bug, never a card."""
    if not isinstance(amount, Decimal):
        raise RuntimeError(f"an approval amount must be a Decimal, not {type(amount).__name__}")
    if not amount.is_finite():
        raise RuntimeError("an approval amount must be finite")
    places = MINOR_UNITS.get(currency, 2)
    exp = Decimal(1).scaleb(-places)
    try:
        quantized = amount.quantize(exp)
    except InvalidOperation:
        raise RuntimeError(f"an approval amount has more than {places} decimal places for {currency}") from None
    if amount != quantized:
        raise RuntimeError(f"an approval amount has more than {places} decimal places for {currency}")
    return format(quantized, "f")


def to_card(needs: ApprovalNeeds, currency: str) -> dict | None:
    """The card form of a stated need, each empty part left out. None when the
    need is empty, so the card stays exactly as today."""
    if is_empty(needs):
        return None
    out: dict = {}
    if needs.amount is not None:
        out["amount"] = format_amount(needs.amount, currency)
    if needs.rights:
        out["rights"] = sorted(needs.rights)
    if needs.approvers:
        out["approvers"] = sorted(needs.approvers)
    if needs.waits_for:
        out["waits_for"] = needs.waits_for
    return out or None


def declared_rights(needs_dict: dict | None) -> list[str]:
    """The extra rights a stored card needs, or none."""
    if not isinstance(needs_dict, dict):
        return []
    rights = needs_dict.get("rights", [])
    return list(rights) if isinstance(rights, list) else []


def approver_group(needs_dict: dict | None) -> tuple[list[str], str]:
    """The stored approver group and its words, or an empty group."""
    if not isinstance(needs_dict, dict):
        return ([], "")
    approvers = needs_dict.get("approvers", [])
    waits_for = needs_dict.get("waits_for", "")
    if not isinstance(approvers, list):
        approvers = []
    if not isinstance(waits_for, str):
        waits_for = ""
    return (list(approvers), waits_for)


def missing_rights(conn, person_id: str, company_id: str, contract_name: str, needs_dict: dict | None) -> list[str]:
    """Every right the person lacks for the card: the action's rights plus the
    card's stated rights, in order."""
    from . import principals

    wanted = (*principals.rights_to_approve(contract_name), *declared_rights(needs_dict))
    return [r for r in wanted if not principals.holds(conn, person_id, company_id, r)]


def in_group(person_id: str, needs_dict: dict | None) -> bool:
    """True when the card names no group, or the person is in it."""
    approvers, _ = approver_group(needs_dict)
    return not approvers or person_id in approvers


def may_approve(conn, person_id: str, company_id: str, contract_name: str, needs_dict: dict | None) -> bool:
    """True when the person holds the action's rights plus the card's stated
    rights, and is in its approver group when it names one."""
    return not missing_rights(conn, person_id, company_id, contract_name, needs_dict) and in_group(
        person_id, needs_dict)


def check_may_approve(conn, person_id: str, company_id: str, contract_name: str, needs_dict: dict | None) -> None:
    """Refuse as today when the person may not approve the card: the same
    sentences for a missing right, with stated rights among the missing, and
    the group words for a person outside the group. Nothing is claimed."""
    from . import principals

    if not principals.holds(conn, person_id, company_id, "approve", "post"):
        raise Refusal("You may not approve and post in this company; nothing was saved.", "forbidden")
    missing = missing_rights(conn, person_id, company_id, contract_name, needs_dict)
    if missing:
        raise Refusal(f"You may not {' and '.join(missing)} in this company; nothing was saved.", "forbidden")
    approvers, waits_for = approver_group(needs_dict)
    if approvers and person_id not in approvers:
        raise Refusal(f"That card waits for {waits_for}; nothing was saved.", "forbidden")


def check_at_propose(conn, contract_name: str, needs_dict: dict | None) -> None:
    """A stated need checked where the card is made: each right is known, each
    approver is a principal, a group has its words within their cap, and the
    amount matches the plugin's manifest list. Each break is a contract bug:
    the propose stores no card and raises."""
    from . import plugins, principals

    for right in declared_rights(needs_dict):
        if right not in PERMISSIONS:
            raise RuntimeError(f"approval needs for {contract_name} names unknown right {right!r}")
    approvers, waits_for = approver_group(needs_dict)
    if approvers and not waits_for:
        raise RuntimeError(f"approval needs for {contract_name} names approvers without waits_for")
    if len(waits_for) > CARD_VALUE_MAX:
        raise RuntimeError(
            f"approval needs waits_for for {contract_name} is longer than {CARD_VALUE_MAX} characters")
    for pid in approvers:
        try:
            principals.by_id(conn, pid)
        except Refusal:
            raise RuntimeError(
                f"approval needs for {contract_name} names unknown principal {pid!r}") from None
    plugin_name = plugins.REGISTRY.contract_plugin.get(contract_name)
    if plugin_name is None:
        return
    plugin = plugins.REGISTRY.plugins.get(plugin_name)
    listed = contract_name in list(getattr(plugin.manifest, "approval_amounts", []) or [])
    has_amount = isinstance(needs_dict, dict) and "amount" in needs_dict
    if listed and not has_amount:
        raise RuntimeError(f"{contract_name} is listed in approval_amounts but its preview gave no amount")
    if not listed and has_amount:
        raise RuntimeError(f"{contract_name} gave an approval amount but is not listed in approval_amounts")


def ask_slot(ctx: Ctx, contract_name: str, amount_text: str, currency: str,
             preparer_id: str) -> tuple[list[str], str] | None:
    """The approver group the enabled filler names for the amount, or None when
    no filler is enabled or it answers nothing. A malformed answer is a bug in
    the filler and raises."""
    from . import plugins

    try:
        _, fn = plugins.REGISTRY.slot_filler(SLOT, plugins.enabled_plugins(ctx.conn))
    except plugins.EmptySlot:
        return None
    answer = fn(ctx, contract_name, amount_text, currency, preparer_id)
    if answer is None:
        return None
    if isinstance(answer, dict):
        approvers, waits_for = answer.get("approvers", []), answer.get("waits_for", "")
    elif isinstance(answer, (list, tuple)) and len(answer) == 2:
        approvers, waits_for = answer
    else:
        raise RuntimeError(f"the {SLOT} filler for {contract_name} answered in a shape that is not a group")
    if (not isinstance(approvers, (list, tuple)) or not approvers
            or not all(isinstance(x, str) and x for x in approvers)):
        raise RuntimeError(f"the {SLOT} filler for {contract_name} named no approvers")
    if not isinstance(waits_for, str) or not waits_for:
        raise RuntimeError(f"the {SLOT} filler for {contract_name} named approvers without waits_for")
    if len(waits_for) > CARD_VALUE_MAX:
        raise RuntimeError(
            f"the {SLOT} filler for {contract_name} gave waits_for longer than {CARD_VALUE_MAX} characters")
    return (list(approvers), waits_for)
