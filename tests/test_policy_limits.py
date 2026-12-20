"""The owner's posting limit: with none set every write asks as today; only the owner sets it, by its own card; a
negative or unscaled limit is refused; the limit row survives a backup round trip. Books in USD (the demo books),
the owner and Priya, a bookkeeper who holds draft but not approve."""
from __future__ import annotations

from sqlalchemy import select

from backup.backup_support import open_target, pg_new  # noqa: F401  (the fixture)
from erpclaw_core import backup as bk, door
from erpclaw_core import models as m
from test_policy_posts import asks, card_row, invoice, person, priya, set_limit
import pytest

OWNER_ONLY = "Only the owner may set the posting limit."


@pytest.mark.postgres_only(reason="backup and restore run only on PostgreSQL books")
def test_no_limits_then_the_owner_sets_the_limit(engine, tmp_path, pg_new):  # noqa: F811
    """Tests 1 and 2: with no limit row a routine invoice of 120.00 returns a card, as today, and the read lists no
    limit. The owner's set_policy_limit of 500.00 is itself a card (setting a limit always asks); approved, it posts,
    the read shows 500.00 USD, and a backup round trip reads the same row back."""
    owner = door.person(engine)
    asks(engine, owner, "create_invoice", invoice("120.00"))
    read = door.act(engine, "list_policy_limits", {}, owner)
    assert (read["kind"], read["data"]["limits"]) == ("read", [])
    assert read["text"] == "No posting limit is set, so every write asks for approval."

    card = asks(engine, owner, "set_policy_limit", {"amount": "500.00"})
    assert card["approvable"] is True
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted" and "Posted within" not in posted["text"]
    read = door.act(engine, "list_policy_limits", {}, owner)
    [row] = read["data"]["limits"]
    assert (row["routine_limit"], row["currency"], row["set_by"]) == ("500.00", "USD", "owner")
    assert read["amounts"] == [{"what": "amount", "of": None, "value": "500.00", "currency": "USD"}]

    bk.backup(engine, tmp_path / "b")
    target = pg_new()
    bk.restore(tmp_path / "b", target)
    restored = open_target(target)
    try:
        with restored.connect() as conn:
            back = dict(conn.execute(select(m.policy_limit)).mappings().one())
    finally:
        restored.dispose()
    assert (format(back["routine_limit"], "f"), back["currency"], back["set_by"]) == ("500.00", "USD", "owner")


@pytest.mark.postgres_only("roles and grants")
def test_only_the_owner_sets_a_limit_and_never_below_zero(engine):
    """Tests 3 and 4: Priya's set_policy_limit is refused owner_only with its exact words before any card, and so
    is a manager's; the owner's card approved by a manager is refused owner_only at its commit and sets nothing.
    A limit of -10.00, or one with more places than the books' currency, is refused as an invalid field."""
    owner = door.person(engine)
    keeper = priya(engine)
    manager = person(engine, "Morgan", ["view", "draft", "approve", "post"])
    for who in (keeper, manager):
        refused = door.act(engine, "set_policy_limit", {"amount": "500.00"}, who)
        assert (refused["kind"], refused["code"], refused["text"]) == ("refusal", "owner_only", OWNER_ONLY)
    card = asks(engine, owner, "set_policy_limit", {"amount": "500.00"})
    assert door.waiting(engine, manager) == []
    refused = door.approve(engine, card["card_id"], card["digest"], manager)
    assert (refused["kind"], refused["code"], refused["text"]) == (
        "refusal", "owner_only", f"Nothing was saved: {OWNER_ONLY}")
    assert card_row(engine, card["card_id"])["approved_by"] == manager["id"]
    assert door.act(engine, "list_policy_limits", {}, owner)["data"]["limits"] == []

    for amount in ("-10.00", "10.005"):
        refused = door.act(engine, "set_policy_limit", {"amount": amount}, owner)
        assert (refused["kind"], refused["code"], refused["field"]) == ("refusal", "invalid_field", "amount")
