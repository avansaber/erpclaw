"""Migration 0026 on older books: the six chart rows appear, a company that already holds one of the numbers keeps
its own account, the four new account types are accepted, and old postings verify."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from conftest import account_as_the_books_hold_it, drop_everything, empty_books
from erpclaw_core import accounts, ledger
from erpclaw_core import models as m
from erpclaw_core import setup
from erpclaw_core.common import Ctx, new_id, now
from erpclaw_core.migrate import applied_core_revision, upgrade

NEW_NUMBERS = {"4120", "6830", "6100", "6200", "6210", "6300"}
LATER_NUMBERS = {"1910", "1920", "2180", "5220", "5240"}  # chart rows of a later revision, not in books at 0025
NEW_TYPES = {"cash": ("asset", "debit"), "fixed_asset": ("asset", "debit"), "depreciation": ("expense", "debit"),
             "accumulated_depreciation": ("asset", "credit")}
SIDES = {"asset": "debit", "expense": "debit", "liability": "credit", "equity": "credit", "income": "credit"}


def _old_books(conn) -> str:
    """Books as an engine at revision 0025 left them: one company with the chart before the six rows, an open year,
    and one posting."""
    upgrade(conn, "0025")
    cid = new_id()
    conn.execute(m.company.insert().values(id=cid, name="Old Co", functional_currency="USD",
                                           fiscal_year_start_month=1, date_order=None, time_zone="UTC",
                                           status="ready", created_at=now()))
    conn.execute(m.posting_chain_head.insert().values(company_id=cid, last_seq=0, last_hash="0" * 64))
    ids: dict[str, str] = {}
    for number, aname, root, atype, grp, parent in setup.CHART:
        if number in NEW_NUMBERS or number in LATER_NUMBERS:
            continue
        ids[number] = new_id()
        side = setup.SIDES[number] if number in setup.SIDES else SIDES[root]
        conn.execute(m.account.insert().values(id=ids[number], company_id=cid, number=number, name=aname,
                                              root_type=root, account_type=atype, is_group=grp,
                                              parent_id=ids.get(parent) if parent else None,
                                              frozen=False, normal_side=side))
    setup.open_year(conn, cid, 2026, 1)
    ctx = Ctx(conn, cid, "Old Co", "USD", date(2026, 5, 1))
    with account_as_the_books_hold_it(conn):  # today's ledger posts; these books have no later account column
        ledger.post(ctx, date(2026, 5, 1), "ground_old", new_id(),
                    [ledger.Line(ids["1100"], debit=Decimal("100.00")),
                     ledger.Line(ids["4100"], credit=Decimal("100.00"))])
    return cid


def test_migration_0026_adds_the_chart_rows_and_old_postings_verify():
    eng = empty_books()
    try:
        with eng.begin() as conn:
            cid = _old_books(conn)
            assert applied_core_revision(conn) == "0025"
        with eng.begin() as conn:
            upgrade(conn, "0026")
            with account_as_the_books_hold_it(conn):  # read as an engine at 0026 reads them
                assert applied_core_revision(conn) == "0026"
                rows = conn.execute(select(m.account).where(m.account.c.company_id == cid)).mappings().all()
                number_of = {r["id"]: r["number"] for r in rows}
                got = {r["number"]: (r["name"], r["root_type"], number_of[r["parent_id"]], r["normal_side"],
                                     r["account_type"], r["is_group"], r["frozen"])
                       for r in rows if r["number"] in NEW_NUMBERS}
                assert got == {
                    "4120": ("Discounts Given", "income", "4000", "debit", None, False, False),
                    "6830": ("Bad Debt Expense", "expense", "6000", "debit", None, False, False),
                    "6100": ("Rent", "expense", "6000", "debit", None, False, False),
                    "6200": ("Electricity", "expense", "6000", "debit", None, False, False),
                    "6210": ("Phone", "expense", "6000", "debit", None, False, False),
                    "6300": ("Office Supplies", "expense", "6000", "debit", None, False, False),
                }
                assert ledger.verify_chain(conn, cid) is None
                assert ledger.trial_balance_difference(Ctx(conn, cid, "Old Co", "USD", date(2026, 5, 1))) == 0
    finally:
        drop_everything(eng)
        eng.dispose()


def test_migration_0026_keeps_a_companys_own_account_and_accepts_the_new_types():
    eng = empty_books()
    try:
        with eng.begin() as conn:
            cid = _old_books(conn)
            conn.execute(m.account.insert().values(id=new_id(), company_id=cid, number="6100", name="Our Rent",
                                                  root_type="expense", account_type=None, is_group=False,
                                                  parent_id=None, frozen=False, normal_side="debit"))
        with eng.begin() as conn:
            upgrade(conn, "0026")
            with account_as_the_books_hold_it(conn):  # read as an engine at 0026 reads them
                rows = conn.execute(select(m.account).where(m.account.c.company_id == cid,
                                                            m.account.c.number == "6100")).mappings().all()
                assert [(r["name"], r["parent_id"]) for r in rows] == [("Our Rent", None)]
                ctx = Ctx(conn, cid, "Old Co", "USD", date(2026, 5, 1))
                for i, (atype, (root, side)) in enumerate(NEW_TYPES.items()):
                    if side == "credit":  # contra roles state their side, like any contra account
                        parent = accounts.find_account(ctx, "1000")
                        conn.execute(m.account.insert().values(
                            id=new_id(), company_id=cid, number=f"80{i}0", name=atype, root_type=root,
                            account_type=atype, is_group=False, parent_id=parent["id"], frozen=False,
                            normal_side="credit"))
                        continue
                    parent, aid = accounts.find_account(ctx, "1000" if root == "asset" else "6000"), new_id()
                    conn.execute(m.account.insert().values(  # the side left out: the table default applies
                        id=aid, company_id=cid, number=f"80{i}0", name=atype, root_type=root, account_type=atype,
                        is_group=False, parent_id=parent["id"], frozen=False))
                    row = conn.execute(select(m.account).where(m.account.c.id == aid)).mappings().one()
                    assert (row["account_type"], row["normal_side"]) == (atype, side)
                assert ledger.verify_chain(conn, cid) is None
    finally:
        drop_everything(eng)
        eng.dispose()
