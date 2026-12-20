"""change_account: one card sets an account's role, and each refusal names its reason."""
from __future__ import annotations

import pytest
from sqlalchemy import select, update

from erpclaw_core import approvals, door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.db import make_engine
from erpclaw_core.plugins import REGISTRY


@pytest.fixture
def rt(engine, runtime_login):
    """An engine connected as the runtime login."""
    eng = make_engine(runtime_login)
    yield eng
    eng.dispose()


def _role(engine, number) -> str | None:
    with engine.connect() as conn:
        return conn.execute(select(m.account.c.account_type).where(
            m.account.c.number == number)).scalar_one()


def _refuse(engine, owner, fields) -> dict:
    out = door.act(engine, "change_account", fields, owner)
    assert out["kind"] == "refusal", out
    return out


def test_change_account_sets_a_role_through_a_card(engine):
    owner = door.person(engine)
    assert _role(engine, "6100") is None
    card = door.act(engine, "change_account", {"account": "6100", "role": "depreciation"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Change an account's role"
    rows = [(row["label"], row["value"]) for row in card["rows"][1:]]
    assert rows == [("Account", "6100 Rent"), ("Role", "none → depreciation")]
    assert all(row["amounts"] == [] for row in card["rows"])
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "6100 Rent now holds the depreciation role."
    assert posted["data"] == {"number": "6100", "name": "Rent", "role": "depreciation"}
    assert posted["ledger"] == []
    assert _role(engine, "6100") == "depreciation"
    with engine.connect() as conn:
        audit = conn.execute(select(m.audit_log).where(
            m.audit_log.c.action == "change_account").order_by(m.audit_log.c.at)).mappings().all()
    assert len(audit) == 1
    assert audit[0]["document_type"] == "account"


def test_change_account_refuses_an_unknown_role(engine):
    owner = door.person(engine)
    out = _refuse(engine, owner, {"account": "6100", "role": "wizardry"})
    assert out["code"] == "role_unknown"
    assert out["text"] == "I can't find a role called 'wizardry'."
    assert out["field"] == "role"
    declared = {role.name for plugin in REGISTRY.plugins.values() for role in plugin.manifest.account_roles}
    assert declared >= set(m.ACCOUNT_TYPES)
    assert {c["label"] for c in out["choices"]} == declared
    assert _role(engine, "6100") is None


def test_change_account_refuses_a_root_it_does_not_fit(engine):
    owner = door.person(engine)
    out = _refuse(engine, owner, {"account": "6100", "role": "suspense"})
    assert out["code"] == "role_account_mismatch"
    assert out["text"] == ("The suspense role needs an asset, debit-normal account; "
                           "6100 Rent is expense, debit-normal.")
    assert _role(engine, "6100") is None


def test_change_account_refuses_a_side_it_does_not_fit(engine):
    owner = door.person(engine)
    out = _refuse(engine, owner, {"account": "1300", "role": "accumulated_depreciation"})
    assert out["code"] == "role_account_mismatch"
    assert out["text"] == ("The accumulated_depreciation role needs an asset, credit-normal account; "
                           "1300 Inventory is asset, debit-normal.")
    assert _role(engine, "1300") == "stock"


def test_change_account_refuses_a_single_holder_role_another_account_holds(engine):
    owner = door.person(engine)
    out = _refuse(engine, owner, {"account": "4120", "role": "sales_returns"})
    assert out["code"] == "several_sales_returns_accounts"
    assert out["text"] == ("4130 Sales Returns already holds the sales returns role, "
                           "and only one account may hold it.")
    assert _role(engine, "4120") is None


def test_a_role_many_accounts_hold_is_set_beside_its_holder(engine):
    owner = door.person(engine)
    added = door.act(engine, "add_account", {"name": "Till", "parent": "1000", "number": "1150"}, owner)
    assert door.approve(engine, added["card_id"], added["digest"], owner)["kind"] == "posted"
    card = door.act(engine, "change_account", {"account": "Till", "role": "bank"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["text"] == "1150 Till now holds the bank role."
    assert (_role(engine, "1100"), _role(engine, "1150")) == ("bank", "bank")


def test_change_account_refuses_a_group_account(engine):
    owner = door.person(engine)
    out = _refuse(engine, owner, {"account": "6000", "role": "depreciation"})
    assert out["code"] == "group_account"
    assert out["text"] == "6000 Expenses is a group account; only a leaf account holds a role."


def test_change_account_refuses_a_frozen_account(engine):
    owner = door.person(engine)
    with engine.begin() as conn:
        ctx = company_ctx(conn)
        conn.execute(update(m.account).where(m.account.c.company_id == ctx.company_id,
                                            m.account.c.number == "6100").values(frozen=True))
    out = _refuse(engine, owner, {"account": "6100", "role": "depreciation"})
    assert out["code"] == "frozen_account"
    assert out["text"] == "6100 Rent is frozen."
    assert _role(engine, "6100") is None


def test_change_account_refuses_when_no_role_is_given(engine):
    owner = door.person(engine)
    out = _refuse(engine, owner, {"account": "6100"})
    assert out["code"] == "change_missing"
    assert out["text"] == "Name what changes: the name, the number, the parent, the role, or archived."


def test_change_account_refuses_an_unknown_account(engine):
    owner = door.person(engine)
    out = _refuse(engine, owner, {"account": "No Such Account", "role": "suspense"})
    assert out["code"] == "account_unknown"


def test_change_account_asks_when_two_accounts_match(engine):
    owner = door.person(engine)
    out = _refuse(engine, owner, {"account": "Goods Sold", "role": "suspense"})
    assert out["code"] == "account_ambiguous"
    assert "Which one?" in out["text"]


def test_setting_the_same_role_is_a_no_change_card(engine):
    owner = door.person(engine)
    card = door.act(engine, "change_account", {"account": "1300", "role": "stock"}, owner)
    assert card["kind"] == "card", card
    rows = [(row["label"], row["value"]) for row in card["rows"][1:]]
    assert rows == [("Account", "1300 Inventory"), ("Role", "inventory (no change)")]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "1300 Inventory already holds the inventory role; nothing changed."
    assert _role(engine, "1300") == "stock"


def test_a_skipped_role_is_set_later_and_the_lookup_works(engine):
    owner = door.person(engine)
    with engine.begin() as conn:  # books whose own account held 1910, so the role row was skipped
        ctx = company_ctx(conn)
        name = ctx.company_name
        conn.execute(update(m.account).where(m.account.c.company_id == ctx.company_id,
                                            m.account.c.number == "1910").values(
            name="Owner Deposits", account_type=None))
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            ledger.account_by_type(ctx, "opening_clearing")
    assert caught.value.code == "no_opening_clearing_account"
    assert caught.value.message == f"{name} has no temporary opening account."
    added = door.act(engine, "add_account", {"name": "Temporary Opening", "parent": "1000", "number": "1930"}, owner)
    assert added["kind"] == "card", added
    assert door.approve(engine, added["card_id"], added["digest"], owner)["kind"] == "posted"
    card = door.act(engine, "change_account", {"account": "Temporary Opening", "role": "opening_clearing"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "1930 Temporary Opening now holds the temporary opening role."
    assert _role(engine, "1930") == "opening_clearing"
    assert _role(engine, "1910") is None
    with engine.connect() as conn:
        found = ledger.account_by_type(company_ctx(conn), "opening_clearing")
    assert (found["number"], found["name"]) == ("1930", "Temporary Opening")


def test_the_runtime_login_approves_a_role_change(engine, rt):
    card = approvals.propose(rt, REGISTRY.contracts["change_account"],
                             {"account": "6100", "role": "depreciation"})
    assert card.status == "card", card.text
    out = approvals.approve(rt, card.approval_id, card.digest)
    assert out.status == "committed", out.text
    assert _role(engine, "6100") == "depreciation"
