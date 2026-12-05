"""The matcher picks the first switched-on rule whose conditions all meet."""
from __future__ import annotations

from decimal import Decimal

import pytest
from conftest import drop_everything, empty_books

from erpclaw_bank import rule_match
from erpclaw_core import db, door, setup
from erpclaw_core.common import company_ctx


def approve(engine, owner, card):
    assert card["kind"] == "card", card
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


@pytest.fixture
def books(monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-15")
    eng = empty_books()
    try:
        setup.create_company(eng, "Test Co")
        db.mark_demo(eng)
        owner = door.person(eng)
        approve(eng, owner, door.act(eng, "add_bank_account", {
            "name": "Savings 4421", "bank": "First Bank", "account_no": "4421"}, owner))
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _propose(engine, amount, description):
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return rule_match.propose(ctx, {"amount": amount, "description": description})


def _add(engine, owner, **fields):
    base = {"entry_kind": "expense", "account": "6300"}
    base.update(fields)
    if base.get("entry_kind") == "payment" and "account" not in fields:
        base.pop("account", None)
    return approve(engine, owner, door.act(engine, "add_bank_rule", base, owner))


def test_first_priority_wins(books):
    engine, owner = books
    _add(engine, owner, name="First", text="fee")
    _add(engine, owner, name="Second", text="fee")
    found = _propose(engine, Decimal("-12.00"), "Monthly fee")
    assert found is not None and found["rule"] == "First"
    assert found["entry_kind"] == "expense"


def test_inactive_rule_is_skipped(books):
    engine, owner = books
    _add(engine, owner, name="First", text="fee")
    _add(engine, owner, name="Second", text="fee")
    approve(engine, owner, door.act(engine, "change_bank_rule", {
        "rule": "First", "active": False}, owner))
    found = _propose(engine, Decimal("-12.00"), "Monthly fee")
    assert found is not None and found["rule"] == "Second"


def test_each_direction(books):
    engine, owner = books
    _add(engine, owner, name="Deposits", direction="in")
    _add(engine, owner, name="Withdrawals", direction="out")
    assert _propose(engine, Decimal("10.00"), "any line")["rule"] == "Deposits"
    assert _propose(engine, Decimal("-10.00"), "any line")["rule"] == "Withdrawals"


def test_any_direction_meets_both(books):
    engine, owner = books
    _add(engine, owner, name="Either", direction="any")
    assert _propose(engine, Decimal("10.00"), "x")["rule"] == "Either"
    assert _propose(engine, Decimal("-10.00"), "x")["rule"] == "Either"


def test_bounds_meet_absolute_withdrawal(books):
    engine, owner = books
    _add(engine, owner, name="Mid", min_amount="10.00", max_amount="20.00")
    assert _propose(engine, Decimal("-12.00"), "x")["rule"] == "Mid"
    assert _propose(engine, Decimal("12.00"), "x")["rule"] == "Mid"
    assert _propose(engine, Decimal("-5.00"), "x") is None
    assert _propose(engine, Decimal("-25.00"), "x") is None


def test_contains_ignores_case_and_space_runs(books):
    engine, owner = books
    _add(engine, owner, name="Fees", text="monthly  fee")
    assert _propose(engine, Decimal("-1.00"), "Monthly   FEE")["rule"] == "Fees"


def test_not_contains(books):
    engine, owner = books
    _add(engine, owner, name="Not fees", text_match="not_contains", text="fee")
    assert _propose(engine, Decimal("-1.00"), "Monthly fee") is None
    assert _propose(engine, Decimal("-1.00"), "Rent")["rule"] == "Not fees"


def test_regex_reads_five_hundred_characters(books):
    engine, owner = books
    _add(engine, owner, name="Needle", text_match="regex", text="needle")
    within = "a" * 400 + "needle" + "b" * 194
    assert len(within) == 600
    assert _propose(engine, Decimal("-1.00"), within)["rule"] == "Needle"
    beyond = "a" * 550 + "needle" + "b" * 44
    assert len(beyond) == 600
    assert _propose(engine, Decimal("-1.00"), beyond) is None


def test_proposal_carries_ids_and_memo(books):
    engine, owner = books
    approve(engine, owner, door.act(engine, "add_customer", {"name": "Wayne Enterprises"}, owner))
    _add(engine, owner, name="Receipts", entry_kind="payment",
         party="Wayne Enterprises", memo="thanks")
    found = _propose(engine, Decimal("90.00"), "Wayne payment")
    assert found is not None
    assert (found["rule"], found["entry_kind"]) == ("Receipts", "payment")
    assert found["account_id"] is None
    assert isinstance(found["party_id"], str) and found["party_id"]
    assert found["memo"] == "thanks"
