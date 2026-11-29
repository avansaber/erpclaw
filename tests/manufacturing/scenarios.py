"""A bill setup for writes that move no money."""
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


NO_MONEY_SCENARIOS = {'mfg_bom_save': bom_save}
