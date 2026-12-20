"""Committed card results by operation key."""
from __future__ import annotations

import json

from erpclaw_core import approvals, models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.contracts import Amount, amount_dicts
from erpclaw_core.outcomes import committed_result
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company
import pytest


def _play(engine, contract, args, company_id=None):
    """One approved card; the tests fail otherwise."""
    card = approvals.propose(engine, REGISTRY.contracts[contract], args, company_id=company_id)
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    return out


def _customer(engine, name="Northwind Traders", company_id=None):
    return _play(engine, "add_customer", {"name": name}, company_id=company_id)


def _priced_item(engine):
    return _play(engine, "add_item", {"name": "Consulting", "unit": "hour", "price": "12.3456", "kind": "service"})


def test_figures_and_amounts_come_back_as_stored(engine):
    out = _priced_item(engine)
    assert out.figures == ["12.3456"]
    with engine.connect() as conn:
        found = committed_result(company_ctx(conn), out.operation_key)
    assert found is not None
    assert found.text == out.text
    assert found.data == out.data
    assert found.figures == ["12.3456"]
    assert found.amounts == [Amount("rate", "Consulting", "12.3456", "USD", kind="unit_price")]
    assert amount_dicts(found.amounts) == out.amounts


def test_row_with_neither_figures_nor_amounts_gives_empty_lists(engine):
    out = _customer(engine)
    with engine.connect() as conn:
        found = committed_result(company_ctx(conn), out.operation_key)
    assert found is not None
    assert found.text == out.text
    assert found.data == out.data
    assert found.figures == []
    assert found.amounts == []

    # a row stored with only its text and data, as older books hold it
    with engine.begin() as conn:
        conn.execute(m.operation_outcome.update().where(m.operation_outcome.c.key == out.operation_key).values(
            result_json=json.dumps({"text": out.text, "data": out.data})))
    with engine.connect() as conn:
        found = committed_result(company_ctx(conn), out.operation_key)
    assert found is not None
    assert found.text == out.text
    assert found.data == out.data
    assert found.figures == []
    assert found.amounts == []


def test_contract_filter_keeps_its_own_contract_and_refuses_another(engine):
    item = _priced_item(engine)
    customer = _customer(engine)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        kept = committed_result(ctx, item.operation_key, contract="add_item")
        assert committed_result(ctx, item.operation_key, contract="add_customer") is None
        assert committed_result(ctx, customer.operation_key, contract="add_item") is None
        other = committed_result(ctx, customer.operation_key, contract="add_customer")
    assert kept is not None
    assert kept.text == item.text
    assert kept.figures == ["12.3456"]
    assert amount_dicts(kept.amounts) == item.amounts
    assert other is not None
    assert other.text == customer.text


def test_unknown_key_gives_none(engine):
    _customer(engine)
    with engine.connect() as conn:
        assert committed_result(company_ctx(conn), "no-such-key") is None
        assert committed_result(company_ctx(conn), "no-such-key", contract="add_customer") is None


@pytest.mark.postgres_only("more than one company in one books file")
def test_other_company_row_gives_none(engine):
    with engine.connect() as conn:
        first = company_ctx(conn).company_id
    other = create_company(engine, "Second Books")
    out = _customer(engine, "Harbour Supplies", company_id=other)
    with engine.connect() as conn:
        assert committed_result(company_ctx(conn, company_id=first), out.operation_key) is None
        assert committed_result(company_ctx(conn, company_id=first), out.operation_key,
                                contract="add_customer") is None
        found = committed_result(company_ctx(conn, company_id=other), out.operation_key)
    assert found is not None
    assert found.text == out.text
    assert found.data == out.data


def test_row_that_is_not_committed_gives_none(engine):
    out = _customer(engine)
    with engine.begin() as conn:
        conn.execute(m.operation_outcome.update().where(
            m.operation_outcome.c.key == out.operation_key).values(status="refused"))
    with engine.connect() as conn:
        assert committed_result(company_ctx(conn), out.operation_key) is None
        assert committed_result(company_ctx(conn), out.operation_key, contract="add_customer") is None
