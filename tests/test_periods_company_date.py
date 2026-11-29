from datetime import date, datetime, timezone
from sqlalchemy import update
from erpclaw_core import common, models as m, periods
from test_company_today import _freeze


def test_month_and_fiscal_year_boundaries_use_company_date(engine, monkeypatch):
    with engine.begin() as conn:
        conn.execute(update(m.company).values(time_zone='America/Chicago'))
        for instant in (datetime(2026, 11, 30, 23, 30, tzinfo=timezone.utc),
                        datetime(2026, 12, 1, 4, 30, tzinfo=timezone.utc)):
            _freeze(monkeypatch, instant)
            ctx = common.company_ctx(conn)
            period = periods.period_for('this_month', ctx.today, 1)
            assert (period.start, period.end) == (date(2026, 11, 1), date(2026, 11, 30))
            explicit = periods.period_for('from_to', ctx.today, 1,
                                          start=date(2026, 11, 1), end=date(2026, 11, 30))
            assert (explicit.start, explicit.end) == (date(2026, 11, 1), date(2026, 11, 30))
        explicit = periods.period_for('from_to', date(2027, 1, 1), 1,
                                      start=date(2026, 11, 1), end=date(2026, 11, 30))
        assert (explicit.start, explicit.end) == (date(2026, 11, 1), date(2026, 11, 30))
        _freeze(monkeypatch, datetime(2027, 1, 1, 4, 30, tzinfo=timezone.utc))
        assert periods.fiscal_year_of(common.company_ctx(conn).today, 1) == 2026
