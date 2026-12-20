"""`lock_periods` needs `close_period` to approve, and `periods_not_locked` names it.

The card and the commit check the same right: a person with approve and post
but without `close_period` is shown a `lock_periods` card as not approvable,
while the owner's card is approvable. And `close_year` with an unlocked period
refuses with `periods_not_locked` naming `lock_periods` as its next action,
with `through` the year's last day.
"""
from __future__ import annotations

from datetime import date

from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core import principals as pr
from erpclaw_year_end import gates

from year_end_books import books, close_direct, ctx_of, lock, owner  # noqa: F401
import pytest


@pytest.mark.postgres_only("roles and grants")
def test_lock_periods_needs_close_period_to_approve(books, owner):
    assert pr.rights_to_approve("lock_periods") == ("approve", "post", "close_period")
    with books.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "clerk", ["view", "draft", "approve", "post"], [cid])
        administration.add_principal(conn, "closer", ["view", "draft", "approve", "post", "close_period"], [cid])
    clerk, closer = door.person(books, "clerk"), door.person(books, "closer")

    card = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert card["kind"] == "card", card
    assert card["approvable"] is True
    assert door.waiting(books, clerk) == []

    waiting = door.waiting(books, closer)
    assert [c["card_id"] for c in waiting] == [card["card_id"]]
    assert waiting[0]["approvable"] is True

    refused = door.approve(books, card["card_id"], card["digest"], clerk)
    assert (refused["kind"], refused["code"]) == ("refusal", "forbidden"), refused
    assert "close_period" in refused["text"]
    posted = door.approve(books, card["card_id"], card["digest"], closer)
    assert posted["kind"] == "posted", posted
    assert posted["approved_by"] == "closer"


def _refusal_data(books, label: int) -> tuple:
    with books.connect() as conn:
        ctx = ctx_of(conn)
        refused = gates.refusal_for(gates.evaluate(ctx, label), ctx.currency)
        assert refused is not None
        return refused.code, refused.message, dict(refused.data)


def test_periods_not_locked_names_lock_periods_through_the_year_end(books, owner):
    refused = door.act(books, "close_year", {"year": 2025}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "periods_not_locked"), refused
    assert refused["text"] == "Lock every period of the year first: the period starting 01 Jan 2025 is open."
    assert refused["next_action"] == "lock_periods"
    assert _refusal_data(books, 2025) == (
        "periods_not_locked",
        "Lock every period of the year first: the period starting 01 Jan 2025 is open.",
        {"next_action": "lock_periods", "next_fields": {"through": "2025-12-31"}})

    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    refused = door.act(books, "close_year", {"year": 2026}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "periods_not_locked"), refused
    assert refused["text"] == "Lock every period of the year first: the period starting 01 Jan 2026 is open."
    assert refused["next_action"] == "lock_periods"
    assert _refusal_data(books, 2026) == (
        "periods_not_locked",
        "Lock every period of the year first: the period starting 01 Jan 2026 is open.",
        {"next_action": "lock_periods", "next_fields": {"through": "2026-12-31"}})
