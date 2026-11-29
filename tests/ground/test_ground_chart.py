"""The ground chart: new books hold the six accounts with their parents, roots and sides; 4120 is debit-normal."""
from __future__ import annotations

from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import models as m
from erpclaw_core import setup

# number: (name, root, parent number, side)
SIX = {
    "4120": ("Discounts Given", "income", "4000", "debit"),
    "6830": ("Bad Debt Expense", "expense", "6000", "debit"),
    "6100": ("Rent", "expense", "6000", "debit"),
    "6200": ("Electricity", "expense", "6000", "debit"),
    "6210": ("Phone", "expense", "6000", "debit"),
    "6300": ("Office Supplies", "expense", "6000", "debit"),
}


def test_new_books_hold_the_six_ground_accounts():
    eng = empty_books()
    try:
        cid = setup.create_company(eng, "Ground Co")
        with eng.connect() as conn:
            rows = conn.execute(select(m.account).where(m.account.c.company_id == cid)).mappings().all()
        number_of = {r["id"]: r["number"] for r in rows}
        got = {r["number"]: (r["name"], r["root_type"], number_of.get(r["parent_id"]), r["normal_side"],
                             r["account_type"], r["is_group"], r["frozen"])
               for r in rows if r["number"] in SIX}
        assert set(got) == set(SIX)
        for number, (name, root, parent, side) in SIX.items():
            assert got[number] == (name, root, parent, side, None, False, False), number
        assert got["4120"][3] == "debit"
    finally:
        drop_everything(eng)
        eng.dispose()
