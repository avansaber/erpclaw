"""Card scenarios for the ledger file link: map accounts, make a batch, confirm it, write it again."""
from functools import partial

from sqlalchemy import select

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


def _ready(engine):
    """The app on, one service invoice for Hooli, and every account mapped."""
    with engine.connect() as conn:
        enabled = enabled_plugins(conn)
        company = company_ctx(conn).company_id
    if "ledger_link" not in enabled:
        _save(engine, "switch_on_plugin", plugin="ledger_link")
    with engine.connect() as conn:
        if conn.execute(select(models.party.c.id).where(
                models.party.c.company_id == company,
                models.party.c.name == "Hooli")).scalar_one_or_none() is None:
            _save(engine, "add_customer", name="Hooli")
        accounts = [dict(r) for r in conn.execute(select(models.account).where(
            models.account.c.company_id == company, models.account.c.is_group.is_(False))
            .order_by(models.account.c.number)).mappings()]
        mapped = {r[0] for r in conn.execute(select(models.account_map.c.account_id).where(
            models.account_map.c.company_id == company,
            models.account_map.c.external_system == "QuickBooks Online")).all()}
    rows = [{"account": a["number"], "target": a["name"]} for a in accounts if a["id"] not in mapped]
    if rows:
        _save(engine, "map_ledger_accounts", rows=rows)


def _batch(engine):
    _ready(engine)
    return _save(engine, "make_ledger_batch")["number"]


def map_ledger_accounts(request, engine):
    with engine.connect() as conn:
        enabled = enabled_plugins(conn)
    if "ledger_link" not in enabled:
        _save(engine, "switch_on_plugin", plugin="ledger_link")
    return ({"rows": [{"account": "4100", "target": "Sales"}]},
            "Map 4100 Sales into QuickBooks Online as Sales.")


def make_ledger_batch(request, engine):
    _ready(engine)
    return {}, "Make a journal file of the postings not yet in a batch."


def confirm_ledger_batch(request, engine):
    return {"batch": _batch(engine)}, "Confirm the journal file was imported."


def export_ledger_batch_again(request, engine):
    number = _batch(engine)
    _save(engine, "confirm_ledger_batch", batch=number)
    return {"batch": number}, "Write the journal file again because the first import failed."


NO_MONEY_SCENARIOS = {"map_ledger_accounts": map_ledger_accounts,
                      "make_ledger_batch": make_ledger_batch,
                      "confirm_ledger_batch": confirm_ledger_batch,
                      "export_ledger_batch_again": export_ledger_batch_again}
KIT_SCENARIOS = {action: partial(scenario, None) for action, scenario in NO_MONEY_SCENARIOS.items()}
