"""A valid exchange-rate card for the no-money check."""
from sqlalchemy import select

from erpclaw_core.common import company_ctx, new_id


def set_exchange_rate(request, engine):
    """Pre-insert the same day row so the measured approval rewrites it unchanged:
    the books' money stays byte-identical."""
    tmp_path = request.getfixturevalue("tmp_path")
    monkeypatch = request.getfixturevalue("monkeypatch")
    replay = tmp_path / "replay_empty" / "api.frankfurter.dev"
    replay.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay_empty"))
    from erpclaw_currency import tables as t

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        exists = conn.execute(select(t.currency_rate.c.id).where(
            t.currency_rate.c.company_id == ctx.company_id, t.currency_rate.c.currency == "EUR",
            t.currency_rate.c.rate_date == ctx.today)).first()
        if exists is None:
            conn.execute(t.currency_rate.insert().values(id=new_id(), company_id=ctx.company_id, currency="EUR",
                                                         rate_date=ctx.today, rate="1.085"))
    return ({"currency": "EUR", "rate": "1.085"}, "Set EUR to 1.085.")


NO_MONEY_SCENARIOS = {"set_exchange_rate": set_exchange_rate}


def revalue_open_balances(request, engine):
    """A euro bill of last month at 1.08 and a stored rate of 1.09 from later that month: the run revalues the
    supplier's balance as of last month's last day, reverses it the next day and locks the books through it."""
    import datetime as dt

    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY
    from erpclaw_currency import tables as t

    with engine.begin() as conn:
        ctx = company_ctx(conn)
        end = ctx.today.replace(day=1) - dt.timedelta(days=1)
        start = end.replace(day=1)
        for rate, day in (("1.08", start), ("1.09", start + dt.timedelta(days=10))):
            conn.execute(t.currency_rate.delete().where(
                t.currency_rate.c.company_id == ctx.company_id, t.currency_rate.c.currency == "EUR",
                t.currency_rate.c.rate_date == day))
            conn.execute(t.currency_rate.insert().values(id=new_id(), company_id=ctx.company_id, currency="EUR",
                                                         rate_date=day, rate=rate))
    for action, fields in (("add_supplier", {"name": "Scenario Parts GmbH"}),
                           ("record_bill", {"supplier": "Scenario Parts GmbH", "currency": "EUR",
                                            "date": (start + dt.timedelta(days=2)).isoformat(),
                                            "lines": [{"account": "Electricity", "amount": "800.00"}]})):
        card = approvals.propose(engine, REGISTRY.contracts[action], fields)
        out = approvals.approve(engine, card.approval_id, card.digest)
        assert out.status == "committed", out
    return ({"as_of": end.isoformat()}, f"Revalue the open foreign balances as of {end.isoformat()}.")


MONEY_SCENARIOS = {"revalue_open_balances": revalue_open_balances}
