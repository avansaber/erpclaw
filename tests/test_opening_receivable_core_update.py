"""Core updates reject invalid or stale opening receivable changes."""
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import models as m, opening_position
from erpclaw_core.common import Refusal, company_ctx
from test_opening_customer_linkage import _opening


@pytest.fixture(autouse=True)
def activated(every_feature):
    pass


@pytest.fixture
def receivable(engine):
    _opening(engine, [('old invoice', '1000.00')])
    with engine.connect() as conn:
        return dict(conn.execute(select(m.customer_opening_receivable)).mappings().one())


def assert_refused_unchanged(engine, operation, item, amount):
    with engine.begin() as conn:
        before = dict(conn.execute(select(m.customer_opening_receivable)).mappings().one())
        with pytest.raises(Refusal) as exc:
            operation(company_ctx(conn), item, Decimal(amount))
        assert exc.value.code == 'conflict'
        assert dict(conn.execute(select(m.customer_opening_receivable)).mappings().one()) == before


def test_over_allocation_refused(engine, receivable):
    assert_refused_unchanged(engine, opening_position.settle_customer_receivable, receivable, '1001.00')


def test_closed_balance_refused(engine, receivable):
    with engine.begin() as conn:
        opening_position.settle_customer_receivable(company_ctx(conn), receivable, Decimal('1000.00'))
        paid = dict(conn.execute(select(m.customer_opening_receivable)).mappings().one())
    assert_refused_unchanged(engine, opening_position.settle_customer_receivable, paid, '1.00')


def test_stale_status_refused(engine, receivable):
    stale = dict(receivable, status='paid')
    assert_refused_unchanged(engine, opening_position.settle_customer_receivable, stale, '1.00')
    with engine.begin() as conn:
        opening_position.settle_customer_receivable(company_ctx(conn), receivable, Decimal('1000.00'))
    assert_refused_unchanged(engine, opening_position.settle_customer_receivable, receivable, '1.00')


def test_restore_twice_refused(engine, receivable):
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        opening_position.settle_customer_receivable(ctx, receivable, Decimal('500.00'))
        partial = dict(conn.execute(select(m.customer_opening_receivable)).mappings().one())
        opening_position.restore_customer_receivable(ctx, partial, Decimal('500.00'))
        restored = dict(conn.execute(select(m.customer_opening_receivable)).mappings().one())
    assert_refused_unchanged(engine, opening_position.restore_customer_receivable, restored, '500.00')
    assert_refused_unchanged(engine, opening_position.restore_customer_receivable, partial, '500.00')
