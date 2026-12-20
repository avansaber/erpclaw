"""A bill setup for writes that move no money, kit books for the kit builds and unbuilds that post, and a work
order on those books for the work-order writes."""
from erpclaw_core import models as m
from erpclaw_core.common import company_ctx, new_id
from erpclaw_stock import service as stock


def bom_save(request, engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        warehouse = stock.create_warehouse(ctx, 'BOM warehouse')
        ids = []
        for name in ('ITEM_A', 'COMPONENT_B', 'COMPONENT_C'):
            item = new_id()
            conn.execute(m.item.insert().values(id=item, company_id=ctx.company_id, name=name,
                                                unit='unit', standard_rate='1'))
            stock.make_stock_item(ctx, item, 'fifo')
            ids.append(item)
    return ({'finished_item': ids[0], 'warehouse': warehouse,
             'lines': [{'component': ids[1], 'qty': '1.2345'}, {'component': ids[2], 'qty': '2'}]},
            'Save a bill of materials.')


def _approved(engine, action: str, fields: dict) -> dict:
    """One card of the action proposed and approved; its result's data."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts[action], fields)
    done = approvals.approve(engine, card.approval_id, card.digest)
    assert done.status == 'committed', (done.status, done.text)
    return done.data


def _work_order(engine, *steps: str, operations: list[dict] | None = None) -> str:
    """The kit books with a work order for 10 Motor Housing Unit made from its bill, taken through the steps named
    (release, then complete 4); the order's number."""
    _kit_books(engine, operations=operations)
    number = _approved(engine, 'create_work_order', {'item': 'Motor Housing Unit', 'quantity': '10'})['number']
    if 'release' in steps:
        _approved(engine, 'release_work_order', {'order': number})
    if 'complete' in steps:
        _approved(engine, 'complete_work_order', {'order': number, 'good': '4'})
    return number


def create_work_order(request, engine):
    _kit_books(engine)
    return ({'item': 'Motor Housing Unit', 'quantity': '10'},
            'Make a work order for 10 Motor Housing Unit from its bill of materials.')


def release_work_order(request, engine):
    return {'order': _work_order(engine)}, 'Release the work order for 10 Motor Housing Unit.'


def close_work_order(request, engine):
    return {'order': _work_order(engine, 'release', 'complete')}, 'Close the work order with 4 of 10 made.'


def _press(engine):
    """Press, a work center at 60.00 an hour on 6300 Office Supplies, saved by card."""
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts['add_work_center'], {
        'name': 'Press', 'hour_rate': '60.00', 'expense_account': '6300'})
    assert approvals.approve(engine, card.approval_id, card.digest).status == 'committed'


def add_work_center(request, engine):
    return ({'name': 'Press', 'hour_rate': '60.00', 'expense_account': '6300'},
            'Add a work center Press at 60.00 an hour, absorbed on Office Supplies.')


def change_work_center(request, engine):
    _press(engine)
    return ({'work_center': 'Press', 'hour_rate': '120.00'}, 'Press now costs 120.00 an hour.')


def archive_work_center(request, engine):
    _press(engine)
    return ({'work_center': 'Press'}, 'Archive the Press work center.')


def add_operation(request, engine):
    _press(engine)
    return ({'name': 'Cut', 'work_center': 'Press', 'minutes': '30'}, 'Add an operation Cut: 30 minutes on Press.')


def set_planning_settings(request, engine):
    return {"lead_days": 7, "horizon_days": 30}, "Allow seven lead days and plan thirty days ahead."


def create_planned_work_orders(request, engine):
    from datetime import timedelta

    with engine.connect() as conn:
        delivery = company_ctx(conn).today + timedelta(days=10)
    _kit_books(engine)
    _approved(engine, "create_sales_order", {"customer": "Acme Corporation", "delivery_date": delivery.isoformat(),
                                             "items": [{"item": "Motor Housing Unit", "quantity": "5"}]})
    return {}, "Make the draft work orders for the open sales."


def record_time_log(request, engine):
    _press(engine)
    number = _work_order(engine, 'release', operations=[
        {'operation': 'Cut', 'work_center': 'Press', 'minutes': '30', 'mode': 'actual'}])
    return ({'order': number, 'operation': 'Cut', 'minutes': '45', 'good': '4'},
            'Log 45 minutes for 4 good units on Cut at 45.00 USD.')


NO_MONEY_SCENARIOS = {'mfg_bom_save': bom_save, 'create_work_order': create_work_order,
                      'release_work_order': release_work_order, 'close_work_order': close_work_order,
                      'add_work_center': add_work_center, 'change_work_center': change_work_center,
                      'archive_work_center': archive_work_center, 'add_operation': add_operation,
                      'create_planned_work_orders': create_planned_work_orders,
                      'set_planning_settings': set_planning_settings, 'record_time_log': record_time_log}


def _kit_books(engine, *, operations: list[dict] | None = None):
    """Main Warehouse with 1000 Circuit Board at 0.01 and 100 Copper Wire at 0.0429, and Motor Housing Unit made
    from 1 Circuit Board and 0.1 Copper Wire, saved by card."""
    from datetime import date

    from sqlalchemy import select

    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        warehouse = stock.create_warehouse(ctx, 'Main Warehouse', default=True)
        ids = {}
        for name in ('Circuit Board', 'Copper Wire', 'Motor Housing Unit'):
            ids[name] = conn.execute(select(m.item.c.id).where(m.item.c.company_id == ctx.company_id,
                                                               m.item.c.name == name)).scalar_one()
            stock.make_stock_item(ctx, ids[name], 'fifo')
        trusted = stock.Trusted('the kit scenario books')
        stock.receive(ctx, 'kit-scenario-board', ids['Circuit Board'], warehouse, '1000', '0.01', date(2026, 10, 1),
                      trusted=trusted)
        stock.receive(ctx, 'kit-scenario-wire', ids['Copper Wire'], warehouse, '100', '0.0429', date(2026, 10, 1),
                      trusted=trusted)
        trusted.verify(ctx)
    card = approvals.propose(engine, REGISTRY.contracts['mfg_bom_save'], {
        'finished_item': 'Motor Housing Unit', 'warehouse': 'Main Warehouse',
        'lines': [{'component': 'Circuit Board', 'qty': '1'}, {'component': 'Copper Wire', 'qty': '0.1'}],
        'operations': operations or []})
    assert approvals.approve(engine, card.approval_id, card.digest).status == 'committed'


def build_kit(request, engine):
    _kit_books(engine)
    return ({'item': 'Motor Housing Unit', 'quantity': '1000'},
            'Build 1000 Motor Housing Unit from its components at 14.29 USD.')


def unbuild_kit(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    _kit_books(engine)
    card = approvals.propose(engine, REGISTRY.contracts['build_kit'], {'item': 'Motor Housing Unit',
                                                                       'quantity': '1000'})
    built = approvals.approve(engine, card.approval_id, card.digest)
    assert built.status == 'committed', (built.status, built.text)
    return ({'build': built.data['number'], 'quantity': '400'},
            'Unbuild 400 Motor Housing Unit of the build back into their components at 5.72 USD.')


def complete_work_order(request, engine):
    return ({'order': _work_order(engine, 'release'), 'good': '10'},
            'Complete 10 Motor Housing Unit on the work order at 0.14 USD, the components\' cost.')


def cancel_work_order(request, engine):
    return ({'order': _work_order(engine, 'release', 'complete')},
            'Cancel the work order: its completion of 4 Motor Housing Unit is reversed at 0.06 USD.')


MONEY_SCENARIOS = {'build_kit': build_kit, 'unbuild_kit': unbuild_kit, 'complete_work_order': complete_work_order,
                   'cancel_work_order': cancel_work_order}
