"""`open_fiscal_year` needs `close_period` to approve.

The card and the commit check the same right: a person with approve and post
but without `close_period` is shown an `open_fiscal_year` card as not
approvable, while the owner's card is approvable.
"""
from __future__ import annotations

from sqlalchemy import select

from erpclaw_core import administration, door
from erpclaw_core import models as m
from erpclaw_core import principals as pr

from year_end_books import books, owner  # noqa: F401
import pytest


@pytest.mark.postgres_only("roles and grants")
def test_open_fiscal_year_needs_close_period_to_approve(books, owner):
    assert pr.rights_to_approve("open_fiscal_year") == ("approve", "post", "close_period")
    with books.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "clerk", ["view", "draft", "approve", "post"], [cid])
        administration.add_principal(conn, "closer", ["view", "draft", "approve", "post", "close_period"], [cid])
    clerk, closer = door.person(books, "clerk"), door.person(books, "closer")

    card = door.act(books, "open_fiscal_year", {}, owner)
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
