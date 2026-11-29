"""BOM save validation, exact quantities and immutable revisions."""
import pytest
from sqlalchemy import select

from erpclaw_core import approvals, models as m
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_stock import service as stock


@pytest.fixture
def bom(engine):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        wh = stock.create_warehouse(ctx, 'BOM warehouse')
        items = []
        for name in ('ITEM_A', 'COMPONENT_B', 'COMPONENT_C', 'NON_STOCK'):
            item = new_id()
            conn.execute(m.item.insert().values(id=item, company_id=ctx.company_id, name=name,
                                                unit='unit', standard_rate='1'))
            if name != 'NON_STOCK':
                stock.make_stock_item(ctx, item, 'fifo')
            items.append(item)
    return {'finished_item': items[0], 'warehouse': wh,
            'lines': [{'component': items[1], 'qty': '1.2345'}]}, items


def saved_rows(engine):
    from erpclaw_manufacturing.tables import revision, line, operation
    from erpclaw_stock.tables import TABLES
    with engine.connect() as conn:
        return {t.name: conn.execute(select(t)).all() for t in (revision, line, operation, *TABLES, m.posting, m.ledger_entry)}


def propose(engine, args):
    return approvals.propose(engine, REGISTRY.contracts['mfg_bom_save'], args)


def test_empty_bom_is_refused(engine, bom):
    args, _ = bom
    before = saved_rows(engine)
    with pytest.raises(Refusal) as error:
        propose(engine, {**args, 'lines': []})
    assert error.value.code == 'mfg_bom_empty'
    assert saved_rows(engine) == before


def test_self_component_is_refused(engine, bom):
    args, ids = bom
    before = saved_rows(engine)
    with pytest.raises(Refusal) as error:
        propose(engine, {**args, 'lines': [{'component': ids[0], 'qty': '1'}]})
    assert error.value.code == 'mfg_self_component'
    assert saved_rows(engine) == before


def test_duplicate_component_is_refused(engine, bom):
    args, _ = bom
    before = saved_rows(engine)
    with pytest.raises(Refusal) as error:
        propose(engine, {**args, 'lines': args['lines'] * 2})
    assert error.value.code == 'mfg_duplicate_component'
    assert saved_rows(engine) == before


@pytest.mark.parametrize('qty', ['0', '1.00001', '1.00000'])
def test_bad_quantity_names_field_and_value(engine, bom, qty):
    args, ids = bom
    before = saved_rows(engine)
    with pytest.raises(Refusal) as error:
        propose(engine, {**args, 'lines': [{'component': ids[1], 'qty': qty}]})
    assert error.value.code == 'bad_quantity'
    assert 'qty' in error.value.message and qty in error.value.message
    assert saved_rows(engine) == before


def test_quantity_whole_digit_boundary(engine, bom):
    args, ids = bom
    accepted = '99999999999999'
    rejected = '999999999999999'
    before = saved_rows(engine)
    card = propose(engine, {**args, 'lines': [{'component': ids[1], 'qty': accepted}]})
    assert accepted in str(card.card)
    assert saved_rows(engine) == before
    with pytest.raises(Refusal) as error:
        propose(engine, {**args, 'lines': [{'component': ids[1], 'qty': rejected}]})
    assert error.value.code == 'bad_quantity'
    assert error.value.data['field'] == 'qty' and error.value.data['value'] == rejected
    assert 'qty' in error.value.message and rejected in error.value.message
    assert saved_rows(engine) == before


def test_non_stock_item_is_refused(engine, bom):
    args, ids = bom
    before = saved_rows(engine)
    with pytest.raises(Refusal) as error:
        propose(engine, {**args, 'lines': [{'component': ids[3], 'qty': '1'}]})
    assert error.value.code == 'not_stock_item'
    assert saved_rows(engine) == before


def test_bom_preview_writes_nothing(engine, bom):
    from erpclaw_manufacturing.tables import revision, line, operation
    from erpclaw_stock.tables import TABLES
    args, ids = bom
    args['lines'].append({'component': ids[2], 'qty': '2'})
    tables = (revision, line, operation, *TABLES, m.posting, m.ledger_entry)
    def rows():
        with engine.connect() as conn:
            return {t.name: conn.execute(select(t)).all() for t in tables}
    before = rows()
    card = propose(engine, args)
    assert rows() == before
    assert '1.2345' in str(card.card) and '2' in str(card.card)
    with engine.connect() as conn:
        approval = conn.execute(select(m.approval).where(m.approval.c.id == card.approval_id)).mappings().one()
    assert 'stock_item' in approval['read_set_json']
