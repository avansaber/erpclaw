"""Check 7: a refused card changes nothing; the same card approved two times posts one time.

For each scenario of a write: a declined card changes no table but the card's own record; then a new card of the same
scenario, approved, and approved again with the same id and digest: the second answer is no second commit, and no
table changes.
"""
from __future__ import annotations

from erpclaw_core import door, models as m
from erpclaw_core.plugins import REGISTRY

from .pictures import changed, picture
from .play import CardProblem, approve_card, decline_card, owner, propose_card
from .target import Target

NUMBER = 7
TITLE = "A refused card changes nothing; the same card approved two times posts one time"

# the card's own record: proposing inserts and declining ends a row here, and the card path writes no other table
CARD_TABLES = {m.approval.name}


def check_scenario(engine, action: str, args: dict) -> list[str]:
    """Decline one card of the scenario, then approve a new one twice: one commit, then nothing."""
    problems = []
    before = picture(engine)
    try:
        refused = propose_card(engine, action, args)
        decline_card(engine, refused, action)
    except CardProblem as e:
        return [str(e)]
    leaked = [t for t in changed(before, picture(engine)) if t not in CARD_TABLES]
    if leaked:
        problems.append(f"{action}: a refused card changed {', '.join(leaked)}")
    try:
        card = propose_card(engine, action, args)
        first = approve_card(engine, card, action)
    except CardProblem as e:
        return problems + [str(e)]
    committed = picture(engine)
    try:
        second = door.approve(engine, card["card_id"], card["digest"], owner(engine))
    except Exception as e:  # noqa: BLE001 - an approval that fails is a problem, with its text
        return problems + [f"{action}: approving the same card again failed: {e}"]
    if second.get("kind") != "posted" or second.get("data") != first.get("data"):
        problems.append(f"{action}: approving the same card again is no replay: "
                        f"{second.get('kind')}: {second.get('text')}")
    again = changed(committed, picture(engine))
    if again:
        problems.append(f"{action}: approving the same card again changed {', '.join(again)}")
    return problems


def run(target: Target, engine) -> list[str]:
    """Each write scenario of the target: a refused card changes nothing, and a card commits once."""
    if target.load_error:
        return [target.load_error]
    if target.scenarios_error:
        return [target.scenarios_error]
    problems = []
    for action in sorted(target.scenarios):
        contract = REGISTRY.contracts.get(action)
        if contract is None or contract.effect == "read":
            continue
        try:
            args, _words = target.scenarios[action](engine)
        except Exception as e:  # noqa: BLE001 - one scenario's setup never stops the next
            problems.append(f"{action}: its scenario failed: {e}")
            continue
        problems += check_scenario(engine, action, args)
    return problems
