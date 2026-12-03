"""Check 6: a write that says it moves no money changes no money table.

Its card's books section shows no amount, and after the approval each table with a money column and each ledger head
are the same.
"""
from __future__ import annotations

from erpclaw_core import backup as bk
from erpclaw_core.contracts import moves_money
from erpclaw_core.db import Money, MoneyText
from erpclaw_core.plugins import REGISTRY

from .pictures import changed, picture
from .play import CardProblem, approve_card, propose_card
from .target import Target

NUMBER = 6
TITLE = 'A write that says "no money" changes no money table'

# the ledger tables that hold no money column of their own, named, never inferred: a posting's header (its amounts
# are in ledger_entry) and each ledger head (a hash and a count)
LEDGER_NAMED = ("posting", "posting_chain_head", "stock_head")


def money_picture(engine) -> dict[str, list[str]]:
    """The rows of each table with a money column and each ledger head, by name."""
    with engine.connect() as conn:
        names = {t.name for t in bk.books_tables(conn)
                 if t.name in LEDGER_NAMED or any(isinstance(c.type, (Money, MoneyText)) for c in t.columns)}
    return {name: rows for name, rows in picture(engine).items() if name in names}


def check_scenario(engine, action: str, args: dict) -> list[str]:
    """Play one no-money scenario: no books amount on its card, no money table changed."""
    problems = []
    before = money_picture(engine)
    try:
        card = propose_card(engine, action, args)
    except CardProblem as e:
        return [str(e)]
    shown = [line for line in card.get("books", []) if line.get("amount") is not None]
    if shown:
        problems.append(f"{action}: says it moves no money, and its card's books section shows amounts")
    try:
        approve_card(engine, card, action)
    except CardProblem as e:
        return problems + [str(e)]
    moved = changed(before, money_picture(engine))
    if moved:
        problems.append(f"{action}: says it moves no money, and it changed {', '.join(moved)}")
    return problems


def run(target: Target, engine) -> list[str]:
    """Each no-money scenario of the target leaves every money table and head the same."""
    if target.load_error:
        return [target.load_error]
    if target.scenarios_error:
        return [target.scenarios_error]
    problems = []
    for action in sorted(target.scenarios):
        contract = REGISTRY.contracts.get(action)
        if contract is None or contract.effect == "read" or moves_money(contract):
            continue
        try:
            args, _words = target.scenarios[action](engine)
        except Exception as e:  # noqa: BLE001 - one scenario's setup never stops the next
            problems.append(f"{action}: its scenario failed: {e}")
            continue
        problems += check_scenario(engine, action, args)
    return problems
