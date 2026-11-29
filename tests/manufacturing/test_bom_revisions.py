"""BOM revisions retain their exact quantities and operation keys."""
import pytest
from sqlalchemy import select

from erpclaw_core import approvals
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_manufacturing.tables import revision, line, operation
from test_bom_save import bom, propose


def test_exact_quantity_and_immutable_revisions(engine, bom):
    args, ids = bom
    first = propose(engine, args)
    assert approvals.approve(engine, first.approval_id, first.digest).status == 'committed'
    with engine.connect() as conn:
        before = conn.execute(select(revision)).mappings().all()
        old_lines = conn.execute(select(line)).mappings().all()
    assert str(old_lines[0]['qty']) == '1.2345'
    second = propose(engine, {**args, 'lines': [{'component': ids[2], 'qty': '2.3456'}]})
    assert approvals.approve(engine, second.approval_id, second.digest).status == 'committed'
    with engine.connect() as conn:
        all_revisions = conn.execute(select(revision).order_by(revision.c.rev_no)).mappings().all()
        assert all_revisions[0] == before[0]
        assert conn.execute(select(line).where(line.c.rev_id == before[0]['id'])).mappings().all() == old_lines
        assert [r['rev_no'] for r in all_revisions] == [1, 2]
        assert str(conn.execute(select(line.c.qty).where(line.c.rev_id == all_revisions[1]['id'])).scalar_one()) == '2.3456'
        result = REGISTRY.contracts['mfg_bom_save'].find_by_operation_key(company_ctx(conn), second.operation_key)
        assert result.data['rev_no'] == 2
        assert result.data['lines'] == [{'component': ids[2], 'qty': '2.3456'}]


def test_operation_key_retry_and_conflict(engine, bom):
    args, ids = bom
    card = propose(engine, args)
    result = approvals.approve(engine, card.approval_id, card.digest)
    assert result.status == 'committed'
    contract = REGISTRY.contracts['mfg_bom_save']
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        inp = contract.input_model.model_validate(args)
        assert contract.commit(ctx, inp, card.operation_key).data == result.data
        changed = contract.input_model.model_validate({**args, 'lines': [{'component': ids[2], 'qty': '3'}]})
        with pytest.raises(Refusal):
            contract.commit(ctx, changed, card.operation_key)
        assert len(conn.execute(select(operation)).all()) == 1
        assert len(conn.execute(select(revision)).all()) == 1
