"""add_account: the fuel-costs card, then the books gain one account and no posting."""
from __future__ import annotations

from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_core import models as m

from bookdiff import assert_changes, snapshot


def _owner(engine):
    return door.person(engine)


def _account(engine, number: str) -> dict:
    with engine.connect() as conn:
        row = conn.execute(select(m.account).where(m.account.c.number == number)).mappings().one()
        return dict(row)


def _posting_count(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.posting)).scalar_one()


def test_add_account_fuel_costs_card_then_one_row_and_no_posting(engine):
    owner = _owner(engine)
    postings_before = _posting_count(engine)
    before = snapshot(engine)
    card = door.act(engine, "add_account", {"name": "Fuel costs", "parent": "6000"}, owner)
    assert card["kind"] == "card"
    assert card["title"] == "Add an account"
    rows = [(row["label"], row["value"]) for row in card["rows"][1:]]
    assert rows == [("Account", "6010 Fuel costs"), ("Parent", "6000 Expenses"),
                    ("Type", "leaf"), ("Normal side", "debit")]
    assert all(row["amounts"] == [] for row in card["rows"])
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    assert_changes(before, snapshot(engine), {"approval": {"added": [{"contract": "add_account"}]}})
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted"
    assert posted["ledger"] == []
    row = _account(engine, "6010")
    assert (row["name"], row["root_type"], row["is_group"], row["normal_side"]) == (
        "Fuel costs", "expense", False, "debit")
    assert row["account_type"] is None
    assert row["frozen"] is False
    with engine.connect() as conn:
        parent_number = conn.execute(select(m.account.c.number).where(
            m.account.c.id == row["parent_id"])).scalar_one()
    assert parent_number == "6000"
    assert _posting_count(engine) == postings_before


def test_add_account_same_number_twice_refuses_used(engine):
    owner = _owner(engine)
    first = door.act(engine, "add_account",
                     {"name": "Fuel costs", "parent": "6000", "number": "6010"}, owner)
    assert first["kind"] == "card"
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    refused = door.act(engine, "add_account",
                       {"name": "Oil", "parent": "6000", "number": "6010"}, owner)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "account_number_used"
    assert refused["text"] == "Account number 6010 is already used by Fuel costs."


def test_add_account_same_name_twice_refuses_exists(engine):
    owner = _owner(engine)
    first = door.act(engine, "add_account", {"name": "Fuel costs", "parent": "6000"}, owner)
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    refused = door.act(engine, "add_account", {"name": "fuel  COSTS", "parent": "6000"}, owner)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "account_exists"


def test_add_account_under_leaf_or_unknown_parent_refuses(engine):
    owner = _owner(engine)
    leaf = door.act(engine, "add_account", {"name": "X", "parent": "1100"}, owner)
    assert leaf["kind"] == "refusal"
    assert leaf["code"] == "parent_not_group"
    assert leaf["text"] == "1100 Bank is not a group; pick a group."
    unknown = door.act(engine, "add_account", {"name": "X", "parent": "Nope"}, owner)
    assert unknown["kind"] == "refusal"
    assert unknown["code"] == "account_unknown"
    assert unknown["text"] == "I can't find an account called 'Nope'."


def test_add_account_under_frozen_group_refuses(engine):
    from sqlalchemy import update

    owner = _owner(engine)
    with engine.begin() as conn:
        conn.execute(update(m.account).where(m.account.c.number == "6000").values(frozen=True))
    refused = door.act(engine, "add_account", {"name": "X", "parent": "6000"}, owner)
    assert refused["kind"] == "refusal"
    assert refused["code"] == "frozen_account"
    assert refused["text"] == "6000 Expenses is frozen."


def test_add_account_inherits_root_and_side(engine):
    owner = _owner(engine)
    card = door.act(engine, "add_account", {"name": "Notes payable", "parent": "2000"}, owner)
    assert card["kind"] == "card"
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Parent"] == "2000 Liabilities"
    assert rows["Normal side"] == "credit"
    assert door.approve(engine, card["card_id"], card["digest"], owner)["kind"] == "posted"
    row = _account(engine, rows["Account"].split()[0])
    assert (row["root_type"], row["normal_side"], row["account_type"]) == (
        "liability", "credit", None)
