"""An approval rule and the owner's posting limit together.

A rule whose only approver is the owner does not stop the owner's own entries within the limit. An entry that the
rule sends to another person still asks. The demo books are in USD; the rule is for bills from 100.00, the limit is
500.00 and each bill is 120.00.
"""
from __future__ import annotations

import json

import pytest

from erpclaw_core import door
from test_policy_posts import asks, card_row, posts, priya, set_limit

SUPPLIER = "Lakeside Paper Supply"


def _bill(date: str) -> dict:
    return {"supplier": SUPPLIER, "date": date, "lines": [{"account": "Electricity", "amount": "120.00"}]}


def _approved(engine, owner: dict, action: str, fields: dict) -> None:
    card = asks(engine, owner, action, fields)
    out = door.approve(engine, card["card_id"], card["digest"], owner)
    assert out["kind"] == "posted", out


@pytest.mark.postgres_only("more than one person in one books file")
def test_a_rule_with_only_the_owner_leaves_the_owners_own_entry_without_a_card(engine):
    owner = door.person(engine)
    keeper = priya(engine)
    _approved(engine, owner, "add_supplier", {"name": SUPPLIER})
    _approved(engine, owner, "set_approval_rule",
              {"document": "record_bill", "from_amount": "100.00", "approver": "owner"})
    set_limit(engine, owner, "500.00")

    posts(engine, owner, "record_bill", _bill("2026-10-16"))

    card = asks(engine, keeper, "record_bill", _bill("2026-10-17"))
    assert json.loads(card_row(engine, card["card_id"])["card_json"])["needs"]["approvers"] == [owner["id"]]
