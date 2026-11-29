"""No-money scenario for lock_periods: locking a period posts nothing."""


def lock_periods(request, engine):
    return ({"through": "2025-01-31"}, "Lock the books through 31 January 2025.")


NO_MONEY_SCENARIOS = {"lock_periods": lock_periods}


def close_year(request, engine):
    from erpclaw_core import approvals
    from erpclaw_core.plugins import REGISTRY

    card = approvals.propose(engine, REGISTRY.contracts["lock_periods"], {"through": "2025-12-31"})
    out = approvals.approve(engine, card.approval_id, card.digest)
    assert out.status == "committed", out
    return ({"year": 2025}, "Close fiscal year 2025.")


MONEY_SCENARIOS = {"close_year": close_year}
