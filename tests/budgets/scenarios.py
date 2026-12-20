"""Budget cards on demo books."""
from functools import partial

from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import enabled_plugins


def act(engine, tool, **fields):
    return door.act(engine, tool, fields, door.person(engine))


def approve(engine, card):
    assert card["kind"] == "card", card
    result = door.approve(engine, card["card_id"], card["digest"], door.person(engine))
    assert result["kind"] == "posted", result
    return result


def save(engine, tool, **fields):
    return approve(engine, act(engine, tool, **fields))["data"]


def set_fields(request, engine):
    with engine.connect() as conn:
        enabled = "budgets" in enabled_plugins(conn)
        year = company_ctx(conn).today.year
    if not enabled:
        save(engine, "switch_on_plugin", plugin="budgets")
    for row in act(engine, "list_budgets")["data"]["rows"]:
        if row["account"].startswith("6100 ") and row["year"] == year and row["tag"] is None and not row["archived"]:
            save(engine, "archive_budget", budget=row["number"])
    return {"account": "6100", "year": year, "year_amount": "1000.00", "action": "warn"}, "Set the annual budget."


def existing(action, request, engine):
    fields, _ = set_fields(request, engine)
    number = save(engine, "set_budget", **fields)["number"]
    if action == "change_budget":
        return {"budget": number, "action": "stop"}, "Change the budget action."
    return {"budget": number}, "Archive the budget."


NO_MONEY_SCENARIOS = {"set_budget": set_fields, **{
    name: partial(existing, name) for name in ("change_budget", "archive_budget")}}
KIT_SCENARIOS = {name: partial(scenario, None) for name, scenario in NO_MONEY_SCENARIOS.items()}
