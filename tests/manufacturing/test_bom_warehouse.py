"""Warehouse references must still belong to the company when a BOM is saved."""
import pytest
from sqlalchemy import select

from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company
from erpclaw_manufacturing.tables import line, operation, revision
from erpclaw_stock import service as stock, tables as stock_tables
from test_bom_save import bom, propose


def assert_no_bom_rows(engine):
    with engine.connect() as conn:
        for table in (revision, line, operation):
            assert conn.execute(select(table)).all() == []


def test_missing_warehouse_is_refused_at_plan(engine, bom):
    args, _ = bom
    with pytest.raises(Refusal) as error:
        propose(engine, {**args, 'warehouse': new_id()})
    assert error.value.code == 'not_company_warehouse'
    assert_no_bom_rows(engine)


@pytest.mark.postgres_only("more than one company in one books file")
def test_other_company_warehouse_is_refused_at_plan(engine, bom):
    args, _ = bom
    other_id = create_company(engine, 'Other company')
    with engine.begin() as conn:
        other = company_ctx(conn, company_id=other_id)
        warehouse = stock.create_warehouse(other, 'Other warehouse')
    with engine.connect() as conn:
        owner_id = conn.execute(select(stock_tables.warehouse.c.company_id).where(
            stock_tables.warehouse.c.id == args['warehouse'])).scalar_one()
        ctx = company_ctx(conn, company_id=owner_id)
        contract = REGISTRY.contracts['mfg_bom_save']
        with pytest.raises(Refusal) as error:
            contract.read_set(ctx, contract.input_model.model_validate({**args, 'warehouse': warehouse}))
    assert error.value.code == 'not_company_warehouse'
    assert_no_bom_rows(engine)


@pytest.mark.parametrize('warehouse_kind', ['missing', 'other_company'])
@pytest.mark.postgres_only("more than one company in one books file")
def test_invalid_warehouse_is_refused_in_commit_transaction(engine, bom, warehouse_kind):
    args, _ = bom
    warehouse = new_id()
    if warehouse_kind == 'other_company':
        other_id = create_company(engine, 'Other company')
        with engine.begin() as conn:
            warehouse = stock.create_warehouse(company_ctx(conn, company_id=other_id), 'Other warehouse')
    # Stock's trigger forbids deleting a warehouse, so it cannot be gone by commit time.
    contract = REGISTRY.contracts['mfg_bom_save']
    with pytest.raises(Refusal) as error:
        with engine.begin() as conn:
            owner_id = conn.execute(select(stock_tables.warehouse.c.company_id).where(
                stock_tables.warehouse.c.id == args['warehouse'])).scalar_one()
            contract.commit(company_ctx(conn, company_id=owner_id),
                            contract.input_model.model_validate({**args, 'warehouse': warehouse}), new_id())
    assert error.value.code == 'not_company_warehouse'
    assert_no_bom_rows(engine)
