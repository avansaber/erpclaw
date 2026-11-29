"""Equal names must not collapse distinct customers."""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from erpclaw_core.core_contracts import receivables
from erpclaw_core.periods import Period


def test_equal_customer_names_keep_distinct_party_ids():
    rows = [SimpleNamespace(id='b', name='Equal', city='X', debit=Decimal('10.00'), credit=Decimal('0.00'),
                            functional_debit=Decimal('10.00'), functional_credit=Decimal('0.00')),
            SimpleNamespace(id='a', name='Equal', city='Y', debit=Decimal('10.00'), credit=Decimal('0.00'),
                            functional_debit=Decimal('10.00'), functional_credit=Decimal('0.00'))]
    class Connection:
        def execute(self, query):
            return SimpleNamespace(all=lambda: rows)
    ctx = SimpleNamespace(conn=Connection(), company_id='company', currency='USD', today=date(2026, 10, 26))
    result = receivables(ctx, Period(date(2026, 10, 26), date(2026, 10, 26), ''), None, None)
    assert len(result.rows) == 2 and [r.value for r in result.rows] == [Decimal('10.00'), Decimal('10.00')]
    assert [r.party_id for r in result.rows] == ['a', 'b']


def test_exact_minor_unit_sum_under_small_decimal_context():
    from decimal import localcontext
    rows = [SimpleNamespace(id='a', name='A', city='X',
                            debit=Decimal('123456789012345678901234567890123456789012345.67'),
                            credit=Decimal('0.01'),
                            functional_debit=Decimal('123456789012345678901234567890123456789012345.67'),
                            functional_credit=Decimal('0.01')),
            SimpleNamespace(id='a', name='A', city='X', debit=Decimal('0.00'), credit=Decimal('1.00'),
                            functional_debit=Decimal('0.00'), functional_credit=Decimal('1.00')),
            SimpleNamespace(id='a', name='A', city='X', debit=Decimal('1.00'), credit=Decimal('0.00'),
                            functional_debit=Decimal('1.00'), functional_credit=Decimal('0.00')),
            SimpleNamespace(id='b', name='B', city='Y', debit=Decimal('0.03'), credit=Decimal('0.00'),
                            functional_debit=Decimal('0.03'), functional_credit=Decimal('0.00'))]
    class Connection:
        def execute(self, query):
            return SimpleNamespace(all=lambda: rows)
    ctx = SimpleNamespace(conn=Connection(), company_id='company', currency='USD', today=date(2026, 10, 26))
    with localcontext() as context:
        context.prec = 6
        result = receivables(ctx, Period(ctx.today, ctx.today, ''), None, None)
    assert result.value == Decimal('123456789012345678901234567890123456789012345.69')
    assert [r.party_id for r in result.rows] == ['a', 'b']


def test_empty_and_settled_history_are_distinct():
    from erpclaw_core.contracts import Shown
    from erpclaw_core.metrics import render
    class Connection:
        rows = []
        def execute(self, query):
            return SimpleNamespace(all=lambda: self.rows)
    conn = Connection()
    ctx = SimpleNamespace(conn=conn, company_id='company', currency='USD', today=date(2026, 10, 26))
    period = Period(ctx.today, ctx.today, '')
    empty = receivables(ctx, period, None, None)
    assert empty.value is None and not render(empty, Shown('USD'))[1]
    conn.rows = [SimpleNamespace(id='a', name='A', city='X', debit=Decimal('10.00'), credit=Decimal('10.00'),
                                functional_debit=Decimal('10.00'), functional_credit=Decimal('10.00'))]
    settled = receivables(ctx, period, None, None)
    text, figures = render(settled, Shown('USD'))
    assert settled.value == Decimal('0.00') and '0.00 USD' in text and figures == ['0.00 USD']


def test_zero_net_still_shows_debtor_and_credit():
    from erpclaw_core.contracts import Shown
    from erpclaw_core.metrics import render
    rows = [SimpleNamespace(id='a', name='Debtor', city='X', debit=Decimal('10.00'), credit=Decimal('0.00'),
                            functional_debit=Decimal('10.00'), functional_credit=Decimal('0.00')),
            SimpleNamespace(id='b', name='Credit', city='Y', debit=Decimal('0.00'), credit=Decimal('10.00'),
                            functional_debit=Decimal('0.00'), functional_credit=Decimal('10.00'))]
    class Connection:
        def execute(self, query):
            return SimpleNamespace(all=lambda: rows)
    ctx = SimpleNamespace(conn=Connection(), company_id='company', currency='USD', today=date(2026, 10, 26))
    result = receivables(ctx, Period(ctx.today, ctx.today, ''), None, None)
    text, _ = render(result, Shown('USD'))
    assert result.value == Decimal('0.00') and 'Debtor' in text and 'Credit' in text
    assert '(credit in their favour)' in text and 'nothing outstanding' not in text.lower()
