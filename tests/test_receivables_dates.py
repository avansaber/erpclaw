"""Historical balances follow the postings created by the enabled sales paths."""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import models as m
from erpclaw_core.common import company_ctx
from erpclaw_core.core_contracts import receivables
from erpclaw_core.periods import Period
from erpclaw_core.masters import create_party
from erpclaw_sales import service, tables


@pytest.mark.parametrize('mode', ['payment', 'reverse', 'cancel'])
def test_dated_sales_events(engine, mode):
    invoice_date, payment_date, reversal_date = date(2026, 9, 1), date(2026, 9, 10), date(2026, 9, 20)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        create_party(ctx, 'customer', 'Dated Customer')
        customer = dict(conn.execute(select(m.party).where(m.party.c.name == 'Dated Customer')).mappings().one())
        item = dict(conn.execute(select(m.item).where(m.item.c.name == 'Copper Wire')).mappings().one())
        created = service.create_invoice(ctx, customer, [(item, Decimal('10'))], invoice_date)
        inv = dict(conn.execute(select(tables.invoice).where(tables.invoice.c.id == created['id'])).mappings().one())
        def balance(day):
            return receivables(ctx, Period(day, day, ''), 'Dated Customer', None).value
        assert balance(invoice_date - timedelta(days=1)) is None
        assert balance(invoice_date) == Decimal('280.00')
        assert balance(reversal_date) == Decimal('280.00')
        if mode == 'cancel':
            service.cancel_invoice(ctx, service.plan_cancel(ctx, inv, reversal_date))
        else:
            payment = service.record_payment(ctx, service.plan_payment(ctx, customer, Decimal('100'), payment_date,
                                                                       invoice=inv))
            assert balance(payment_date - timedelta(days=1)) == Decimal('280.00')
            assert balance(payment_date) == Decimal('180.00')
            if mode == 'reverse':
                pay = dict(conn.execute(select(tables.payment).where(tables.payment.c.id == payment['id'])).mappings().one())
                service.reverse_payment(ctx, service.plan_reverse_payment(ctx, pay, reversal_date))
        assert balance(invoice_date - timedelta(days=1)) is None
        assert balance(invoice_date) == Decimal('280.00')
        if mode == 'cancel':
            assert balance(reversal_date - timedelta(days=1)) == Decimal('280.00')
            assert balance(reversal_date) == balance(reversal_date + timedelta(days=1)) == Decimal('0.00')
        else:
            assert balance(payment_date - timedelta(days=1)) == Decimal('280.00')
            assert balance(payment_date) == Decimal('180.00')
            assert balance(reversal_date - timedelta(days=1)) == Decimal('180.00')
            expected = Decimal('280.00') if mode == 'reverse' else Decimal('180.00')
            assert balance(reversal_date) == balance(reversal_date + timedelta(days=1)) == expected


def test_direct_query_caps_future_date():
    from types import SimpleNamespace
    today = date(2026, 10, 26)
    seen = []
    class Connection:
        def execute(self, query):
            seen.append(query.compile().params)
            return SimpleNamespace(all=lambda: [])
    ctx = SimpleNamespace(conn=Connection(), company_id='company', currency='USD', today=today)
    receivables(ctx, Period(today, today + timedelta(days=30), ''), None, None)
    assert today in seen[0].values()
    assert today + timedelta(days=30) not in seen[0].values()


def test_current_excludes_tomorrow_invoice_and_payment(engine):
    from dataclasses import replace
    from erpclaw_core.core_contracts import GetMetric, get_metric
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        create_party(ctx, 'customer', 'Future Customer')
        customer = dict(conn.execute(select(m.party).where(m.party.c.name == 'Future Customer')).mappings().one())
        item = dict(conn.execute(select(m.item).where(m.item.c.name == 'Copper Wire')).mappings().one())
        current = service.create_invoice(ctx, customer, [(item, Decimal('10'))], ctx.today)
        invoice = dict(conn.execute(select(tables.invoice).where(tables.invoice.c.id == current['id'])).mappings().one())
        tomorrow = ctx.today + timedelta(days=1)
        service.create_invoice(ctx, customer, [(item, Decimal('5'))], tomorrow)
        later_ctx = replace(ctx, today=tomorrow)
        service.record_payment(later_ctx, service.plan_payment(later_ctx, customer, Decimal('100'), tomorrow, invoice=invoice))
        result = get_metric(ctx, GetMetric(metric='receivables', customer='Future Customer'))
        assert Decimal(result.data["value"]) == current["total"] and result.data["to"] == str(ctx.today)
        assert result.data["rows"] == [{"name": "Future Customer", "value": str(current["total"])}]
