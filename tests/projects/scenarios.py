"""Card scenarios for keeping project records and invoicing time."""
from functools import partial

from sqlalchemy import func, select

from erpclaw_core import door, models
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import enabled_plugins


def _save(engine, action, **fields):
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    result = door.approve(engine, card["card_id"], card["digest"], owner)
    assert result["kind"] == "posted", result
    return result["data"]


def _project_fields(engine):
    from erpclaw_projects.tables import project

    with engine.connect() as conn:
        enabled = enabled_plugins(conn)
        company = company_ctx(conn).company_id
        customer = conn.execute(select(models.party.c.id).where(
            models.party.c.company_id == company, models.party.c.kind == "customer",
            models.party.c.name == "Hooli")).scalar_one_or_none()
    if "projects" not in enabled:
        _save(engine, "switch_on_plugin", plugin="projects")
    if customer is None:
        _save(engine, "add_customer", name="Hooli")
    with engine.connect() as conn:
        count = conn.execute(select(func.count()).select_from(project).where(project.c.company_id == company)).scalar_one()
    return {"name": f"Harbor {count + 1}", "customer": "Hooli", "bill_rate": "120.00",
            "cost_rate": "40.00", "income_account": "4100"}


def _project(engine):
    return _save(engine, "add_project", **_project_fields(engine))["number"]


def add_project(request, engine):
    return _project_fields(engine), "Add the Harbor project for Hooli at 120.00 bill and 40.00 cost per hour."


def change_project(request, engine):
    return {"project": _project(engine), "bill_rate": "145.00"}, "Change Harbor's bill rate to 145.00."


def close_project(request, engine):
    return {"project": _project(engine)}, "Close Harbor and leave its tag live."


def add_task(request, engine):
    return {"project": _project(engine), "name": "Survey"}, "Add the Survey task to Harbor."


def record_time(request, engine):
    project = _project(engine)
    _save(engine, "add_task", project=project, name="Survey")
    with engine.connect() as conn:
        day = company_ctx(conn).today.isoformat()
    return {"project": project, "task": "Survey", "date": day, "hours": "2"}, "Record two hours of Survey on Harbor."


def cancel_time(request, engine):
    fields, _ = record_time(request, engine)
    entry = _save(engine, "record_time", **fields)
    return {"entry": entry["number"]}, "Cancel the two hours of Survey."


def bill_project_time(request, engine):
    with engine.connect() as conn:
        sales_on = "sales" in enabled_plugins(conn)
    if not sales_on:
        _save(engine, "switch_on_plugin", plugin="sales")
    fields, _ = record_time(request, engine)
    _save(engine, "record_time", **fields)
    return {"project": fields["project"]}, "Bill the two hours of Survey on Harbor."


def _kit_billing(engine):
    """Add the real invoice provider to the kit books for the billing scenario."""
    from erpclaw_core.plugins import REGISTRY, install_plugin
    from erpclaw_plugin_kit.target import _from_entry_point

    if "sales" not in REGISTRY.plugins:
        providers, _ = _from_entry_point("sales")
        missing = {app.name: app for app in providers if app.name not in REGISTRY.plugins}
        REGISTRY.fill([*REGISTRY.plugins.values(), *missing.values()])
        for name in REGISTRY.order:
            if name in missing:
                install_plugin(engine, name)
    return bill_project_time(None, engine)


NO_MONEY_SCENARIOS = {"add_project": add_project, "change_project": change_project, "close_project": close_project,
                      "add_task": add_task, "record_time": record_time, "cancel_time": cancel_time}
MONEY_SCENARIOS = {"bill_project_time": bill_project_time}
KIT_SCENARIOS = {action: partial(scenario, None)
                 for action, scenario in (NO_MONEY_SCENARIOS | MONEY_SCENARIOS).items()}
KIT_SCENARIOS["bill_project_time"] = _kit_billing
