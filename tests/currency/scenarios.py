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
