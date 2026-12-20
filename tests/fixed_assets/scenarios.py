"""Category, register and removal cards on the demo books."""
from calendar import monthrange
from functools import partial

from sqlalchemy import func, select

from erpclaw_core import door, models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import enabled_plugins

NEW_COST = dict(role="fixed_asset", number="1430", name="Machinery cost", parent="1000")
NEW_EXPENSE = dict(role="depreciation", number="6500", name="Depreciation expense", parent="6000")


def save(engine, action, **fields):
    owner = door.person(engine)
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    out = door.approve(engine, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out
    return out["data"]


def add_asset_category(request, engine):
    from erpclaw_fixed_assets.tables import category

    with engine.connect() as conn:
        enabled = enabled_plugins(conn)
        company = company_ctx(conn).company_id
        numbers = set(conn.scalars(select(m.account.c.number).where(m.account.c.company_id == company)))
    if "fixed_assets" not in enabled:
        save(engine, "switch_on_plugin", plugin="fixed_assets")
    if "1390" not in numbers:
        save(engine, "add_account", number="1390", name="Accumulated depreciation", parent="1000")
    with engine.connect() as conn:
        count = conn.scalar(select(func.count()).select_from(category).where(category.c.company_id == company))
    return dict(name=f"Machinery {count + 1}", cost_account="1430", depreciation_account="6500",
                accumulated_account="1390", life_months=36,
                new_accounts=[r for r in (NEW_COST, NEW_EXPENSE) if r["number"] not in numbers]), "Add machinery."


def category_name(engine):
    fields, _ = add_asset_category(None, engine)
    return save(engine, "add_asset_category", **fields)["name"]


def change_asset_category(request, engine):
    return {"category": category_name(engine), "life_months": 48}, "Use a four-year life for this category."


def add_asset(request, engine):
    name = category_name(engine)
    source = save(engine, "record_journal", lines=[{"account": "1430", "debit": "1200.00"},
                                                   {"account": "1100", "credit": "1200.00"}])
    with engine.connect() as conn:
        today = company_ctx(conn).today.isoformat()
    return dict(category=name, source_document=source["number"], name="Press", in_use_date=today), "Register the press."


def asset_number(engine):
    fields, _ = add_asset(None, engine)
    return save(engine, "add_asset", **fields)["number"]


def change_asset(request, engine):
    return {"asset": asset_number(engine), "name": "Shop press"}, "Rename the press."


def remove_asset(request, engine):
    return {"asset": asset_number(engine)}, "Remove the press from the register."


def make_depreciation_schedule(request, engine):
    return {"asset": asset_number(engine)}, "Schedule the monthly depreciation of the press."


def post_depreciation(request, engine):
    fields, _ = make_depreciation_schedule(request, engine)
    save(engine, "make_depreciation_schedule", **fields)
    with engine.connect() as conn:
        today = company_ctx(conn).today
    end = today.replace(day=monthrange(today.year, today.month)[1])
    return dict(fields, through=end.isoformat()), "Post the first month of depreciation."


def reverse_depreciation(request, engine):
    fields, _ = post_depreciation(request, engine)
    save(engine, "post_depreciation", **fields)
    return dict(asset=fields["asset"], month=fields["through"][:7], reversal_date=fields["through"]), "Reverse the month."


def dispose_asset(request, engine):
    with engine.connect() as conn:
        numbers = set(conn.scalars(select(m.account.c.number).where(
            m.account.c.company_id == company_ctx(conn).company_id)))
    if "4230" not in numbers:
        save(engine, "add_account", number="4230", name="Gain on disposal", parent="4000")
    fields, _ = post_depreciation(request, engine)
    save(engine, "post_depreciation", **fields)
    return dict(asset=fields["asset"], disposal_date=fields["through"], kind="sell",
                proceeds_account="1100", proceeds_amount="1000.00", gain_loss_account="4230"), "Sell the press."


def reverse_asset_disposal(request, engine):
    fields, _ = dispose_asset(request, engine)
    save(engine, "dispose_asset", **fields)
    return dict(asset=fields["asset"], reversal_date=fields["disposal_date"]), "Undo the sale of the press."


MONEY_SCENARIOS = {fn.__name__: fn for fn in (post_depreciation, reverse_depreciation,
                                             dispose_asset, reverse_asset_disposal)}
NO_MONEY_SCENARIOS = {fn.__name__: fn for fn in (add_asset_category, change_asset_category, add_asset,
                                                  change_asset, remove_asset, make_depreciation_schedule)}


def kit_setup(fn, engine):
    from erpclaw_core.plugins import REGISTRY, install_plugin
    from erpclaw_plugin_kit.target import _from_entry_point

    for name in ("chart", "journal"):
        if name not in REGISTRY.plugins:
            apps, _ = _from_entry_point(name)
            missing = [app for app in apps if app.name not in REGISTRY.plugins]
            REGISTRY.fill([*REGISTRY.plugins.values(), *missing])
            for app in missing:
                install_plugin(engine, app.name)
    return fn(None, engine)


KIT_SCENARIOS = {name: partial(kit_setup, fn) for name, fn in (NO_MONEY_SCENARIOS | MONEY_SCENARIOS).items()}
