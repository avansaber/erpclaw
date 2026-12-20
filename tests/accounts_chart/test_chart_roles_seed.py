"""New books hold the five role rows, and each single-holder role resolves by lookup."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import empty_books, file_books

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY
from erpclaw_core.setup import create_company

FIVE = (
    ("5220", "Purchase Price Variance", "expense", "purchase_price_variance", "5000", "debit"),
    ("5240", "Standard Cost Variance", "expense", "standard_cost_variance", "5000", "debit"),
    ("2180", "Credit Card Payable", "liability", "credit_card", "2000", "credit"),
    ("1910", "Temporary Opening", "asset", "opening_clearing", "1000", "debit"),
    ("1920", "Suspense", "asset", "suspense", "1000", "debit"),
)

SINGLE = (
    ("purchase_price_variance", "5220"),
    ("standard_cost_variance", "5240"),
    ("opening_clearing", "1910"),
    ("suspense", "1920"),
)


def _chart(engine, cid) -> dict:
    with engine.connect() as conn:
        rows = conn.execute(select(m.account).where(m.account.c.company_id == cid)).mappings().all()
    number_of = {r["id"]: r["number"] for r in rows}
    return {r["number"]: (r["name"], r["root_type"], r["account_type"], r["is_group"],
                          number_of.get(r["parent_id"]), r["normal_side"], r["frozen"]) for r in rows}


def test_new_books_hold_the_five_role_rows(engine):
    engine = file_books(engine)
    cid = create_company(engine, "Role Rows Co")
    got = _chart(engine, cid)
    assert len(got) == 33
    for number, name, root, role, parent, side in FIVE:
        assert got[number] == (name, root, role, False, parent, side, False)
    assert not any(row[6] for row in got.values())


def test_the_role_rows_match_the_catalogue_roots_and_sides(engine):
    engine = file_books(engine)
    cid = create_company(engine, "Catalogue Co")
    with engine.connect() as conn:
        roles = {r["name"]: dict(r) for r in conn.execute(select(m.account_role)).mappings()}
    core = {name for name, r in roles.items() if r["owner"] == "core"}
    assert core == set(m.ACCOUNT_TYPES)
    assert len(core) == 27
    # every other role is one that an app declares, held by that app
    assert {name: r["owner"] for name, r in roles.items() if name not in core} == {
        role.name: plugin.name for plugin in REGISTRY.plugins.values() if plugin.name != "core"
        for role in plugin.manifest.account_roles}
    for name in ("receivable", "payable", "bank", "rounding", "retained_earnings", "income"):
        assert roles[name]["root_type"] is None and roles[name]["normal_side"] is None
    for number, _name, root, role, _parent, side in FIVE:
        assert (roles[role]["root_type"], roles[role]["normal_side"]) == (root, side)
    with engine.connect() as conn:
        rows = dict(conn.execute(select(m.account.c.number, m.account.c.account_type).where(
            m.account.c.company_id == cid, m.account.c.number.in_([n for n, *_ in FIVE]))).all())
    assert rows == {number: role for number, _n, _r, role, _p, _s in FIVE}


@pytest.mark.parametrize("role,number", SINGLE, ids=[r for r, _n in SINGLE])
def test_a_lookup_finds_each_single_holder_role(engine, role, number):
    engine = file_books(engine)
    cid = create_company(engine, "Lookup Co")
    with engine.connect() as conn:
        found = ledger.account_by_type(company_ctx(conn, company_id=cid), role)
    assert (found["number"], found["account_type"]) == (number, role)


def _approve(engine, owner, action, fields):
    card = door.act(engine, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def test_two_card_accounts_share_the_card_role_and_a_lookup_asks(engine):
    owner = door.person(engine)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        name = ctx.company_name
        assert ledger.account_by_number(ctx, "2180")["account_type"] == "credit_card"
    for number, label in (("2181", "Visa 4123"), ("2182", "Mastercard 9876")):
        _approve(engine, owner, "add_account", {"name": label, "parent": "2000", "number": number})
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        for number in ("2181", "2182"):
            assert ledger.account_by_number(ctx, number)["account_type"] is None
    _approve(engine, owner, "change_account", {"account": "2181", "role": "credit_card"})
    _approve(engine, owner, "change_account", {"account": "2182", "role": "credit_card"})
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        assert ledger.account_by_number(ctx, "2181")["account_type"] == "credit_card"
        assert ledger.account_by_number(ctx, "2182")["account_type"] == "credit_card"
        with pytest.raises(Refusal) as caught:
            ledger.account_by_type(ctx, "credit_card")
    assert caught.value.code == "several_credit_card_accounts"
    assert caught.value.message == f"{name} has more than one credit_card account; say which one."


def test_us_books_hold_the_same_rows_and_roles():
    from conftest import drop_everything, empty_books

    from erpclaw_core import db, setup

    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        with eng.connect() as conn:
            cid = conn.execute(select(m.company.c.id)).scalar_one()
        card = door.act(eng, "set_up_company",
                        {"name": "US Roles Co", "currency": "USD", "country": "US"}, owner)
        assert card["kind"] == "card", card
        posted = door.approve(eng, card["card_id"], card["digest"], owner)
        assert posted["kind"] == "posted", posted
        got = _chart(eng, cid)
        for number, name, root, role, parent, side in FIVE:
            assert got[number] == (name, root, role, False, parent, side, False)
    finally:
        drop_everything(eng)
        eng.dispose()
