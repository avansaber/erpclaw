"""The year's close posts its own lines on a merged or an archived income or expense account; every other
posting to such an account stays refused."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from erpclaw_core import door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, new_id

from year_end_books import books, close_direct, ctx_of, lock, owner, post, trading_2026  # noqa: F401


def _done(books, owner, action, fields) -> dict:
    card = door.act(books, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(books, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


def _refused_post(books, number):
    with books.begin() as conn:
        ctx = ctx_of(conn)
        acc = ledger.account_by_number(ctx, number)["id"]
        bank = ledger.account_by_number(ctx, "1100")["id"]
        with pytest.raises(Refusal) as refusal:
            ledger.post(ctx, date(2027, 2, 1), "journal", new_id(),
                        [ledger.Line(acc, debit=Decimal("5.00")), ledger.Line(bank, credit=Decimal("5.00"))])
    return refusal.value.code


def test_close_posts_on_a_merged_and_an_archived_account(books, owner):
    trading_2026(books)
    for number, name in (("6010", "Fuel"), ("6020", "Travel"), ("6030", "Supplies")):
        _done(books, owner, "add_account", {"name": name, "parent": "6000", "number": number})
    post(books, date(2026, 5, 1), "6010", "1100", "30.00")
    post(books, date(2026, 5, 2), "6020", "1100", "450.00")
    post(books, date(2026, 5, 3), "6030", "1100", "120.00")
    _done(books, owner, "merge_accounts", {"source": "6020", "target": "6030"})
    _done(books, owner, "change_account", {"account": "6010", "archived": True})
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))

    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["items"][8]["pass"] is True
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    assert [book["text"] for book in card["books"]] == [
        "4100 Sales: debit 50,000.00", "6010 Fuel: credit 30.00", "6020 Travel: credit 450.00",
        "6030 Supplies: credit 120.00", "6100 Rent: credit 30,000.00",
        "3100 Retained Earnings: credit 19,400.00"]
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert [(line["account"], line["side"], line["amount"]) for line in posted["ledger"][0]["lines"]] == [
        ("4100", "debit", "50000.00"), ("6010", "credit", "30.00"), ("6020", "credit", "450.00"),
        ("6030", "credit", "120.00"), ("6100", "credit", "30000.00"), ("3100", "credit", "19400.00")]
    with books.connect() as conn:
        ctx = ctx_of(conn)
        for number in ("6010", "6020", "6030"):
            assert ledger.balance(ctx, ledger.account_by_number(ctx, number)["id"], date(2026, 12, 31)) == 0
        merged = conn.execute(select(m.account.c.frozen, m.account.c.merged_into_id).where(
            m.account.c.company_id == ctx.company_id, m.account.c.number == "6020")).one()
        assert merged.frozen is True and merged.merged_into_id is not None
    assert _refused_post(books, "6020") == "frozen_account"
    assert _refused_post(books, "6010") == "frozen_account"
