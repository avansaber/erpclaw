"""The factor check of the unit table: plain decimal text above zero, at most 6 places.

A decimal factor such as 0.001 (a gram to the kilogram) is a unit's usual
shape, so the check takes it; an exponent, a backslash, a stray letter, zero,
a negative and a seventh place are refused by the database itself.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from erpclaw_core import models as m

TAKEN = ("0.001", "2.5", "1000")
REFUSED = ("0", "0.00", "-2", "1.1234567", "1e3", r"1\.5", "1x5")


def _company(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(select(m.company.c.id)).scalar_one()


def test_a_decimal_or_whole_factor_inserts(engine):
    cid = _company(engine)
    with engine.begin() as conn:
        for n, factor in enumerate(TAKEN):
            conn.execute(m.uom.insert().values(id=f"u-ok-{n}", company_id=cid, name=f"ok-{n}",
                                               category="check", factor=factor, rounding=2))
        got = {r["name"]: r["factor"] for r in conn.execute(
            select(m.uom.c.name, m.uom.c.factor).where(m.uom.c.category == "check")).mappings()}
    assert got == {f"ok-{n}": factor for n, factor in enumerate(TAKEN)}


@pytest.mark.parametrize("factor", REFUSED)
def test_a_factor_that_is_not_plain_decimal_text_above_zero_is_refused(engine, factor):
    cid = _company(engine)
    with engine.begin() as conn:
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(m.uom.insert().values(id="u-bad", company_id=cid, name="bad",
                                               category="check", factor=factor, rounding=2))
