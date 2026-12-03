"""Check 5: for each scenario of a write that moves money, through the card, the books hold their rules.

Each new posting balances; the chain is whole; the trial balance is zero; and the tables that changed are only the
target's own, the core's, and those of the plugins it reaches by `depends` or by `uses`.
"""
from __future__ import annotations

from decimal import Decimal

from erpclaw_core import ledger
from erpclaw_core.common import company_ctx
from erpclaw_core.contracts import moves_money
from erpclaw_core.manifest import parse_use
from erpclaw_core.models import CORE_TABLES
from erpclaw_core.plugins import REGISTRY

from .pictures import changed, picture
from .play import CardProblem, play
from .target import Target

NUMBER = 5
TITLE = ("For each scenario, through the card: the posting balances, the chain is whole, the trial balance is zero, "
         "and only the plugin's tables and its declared services changed")


def reached(name: str) -> set[str]:
    """The plugins `name` reaches by `depends` or by `uses`, transitively (its declared services)."""
    seen, queue = {name}, [name]
    while queue:
        plugin = REGISTRY.plugins.get(queue.pop())
        if plugin is None:
            continue
        neighbours = list(plugin.manifest.depends)
        neighbours += [parse_use(entry)[0].split(".")[0] for entry in plugin.manifest.uses]
        for other in neighbours:
            if other not in seen:
                seen.add(other)
                queue.append(other)
    return seen - {name}


def allowed_tables(name: str) -> set[str]:
    """The tables a scenario of `name` may change: its own, the core's, and its reached plugins'."""
    names = {name} | reached(name)
    owned = {t for n in names for t in (REGISTRY.plugins[n].manifest.owned_tables if n in REGISTRY.plugins else [])}
    return set(owned) | set(CORE_TABLES)


def _posting_ids(engine) -> set[str]:
    with engine.connect() as conn:
        return set(conn.exec_driver_sql("SELECT id FROM posting").scalars().all())


def _posting_totals(engine, posting_id: str) -> tuple:
    """One posting's lines' functional debits and credits, as the posting rule sums them."""
    with engine.connect() as conn:
        rows = conn.exec_driver_sql(
            "SELECT functional_debit, functional_credit FROM ledger_entry WHERE posting_id = %(p)s",
            {"p": posting_id}).all()
    # plain SQL reads money-as-text columns as text: counted as numbers, as the rule counts them
    debit = sum((Decimal(str(r[0])) for r in rows), Decimal(0))
    credit = sum((Decimal(str(r[1])) for r in rows), Decimal(0))
    return debit, credit


def _card_company(engine, card_id: str) -> str:
    with engine.connect() as conn:
        return conn.exec_driver_sql(
            "SELECT company_id FROM approval WHERE id = %(a)s", {"a": card_id}).scalar_one()


def check_scenario(engine, target: Target, action: str, args: dict) -> list[str]:
    """Play one money scenario and check the books' rules after it."""
    before, postings_before = picture(engine), _posting_ids(engine)
    try:
        card, _ = play(engine, action, args)
    except CardProblem as e:
        return [str(e)]
    problems = []
    for posting_id in sorted(_posting_ids(engine) - postings_before):
        debits, credits = _posting_totals(engine, posting_id)
        if debits != credits:
            problems.append(f"{action}: posting {posting_id} does not balance: "
                            f"debits {debits}, credits {credits}")
    company_id = _card_company(engine, card["card_id"])
    with engine.connect() as conn:
        broken = ledger.verify_chain(conn, company_id)
    if broken is not None:
        problems.append(f"{action}: the chain breaks at posting seq {broken}")
    with engine.connect() as conn:
        difference = ledger.trial_balance_difference(company_ctx(conn, company_id=company_id))
    if difference != 0:
        problems.append(f"{action}: the trial balance differs by {format(difference, 'f')}")
    allowed = allowed_tables(target.plugin.name)
    outside = [t for t in changed(before, picture(engine)) if t not in allowed]
    if outside:
        problems.append(f"{action}: it changed {', '.join(outside)}, outside its own tables and its declared services")
    return problems


def run(target: Target, engine) -> list[str]:
    """Each money scenario of the target, through the card, leaves the books' rules holding."""
    if target.load_error:
        return [target.load_error]
    if target.scenarios_error:
        return [target.scenarios_error]
    problems = []
    for action in sorted(target.scenarios):
        contract = REGISTRY.contracts.get(action)
        if contract is None or contract.effect == "read" or not moves_money(contract):
            continue
        try:
            args, _words = target.scenarios[action](engine)
        except Exception as e:  # noqa: BLE001 - one scenario's setup never stops the next
            problems.append(f"{action}: its scenario failed: {e}")
            continue
        problems += check_scenario(engine, target, action, args)
    return problems
