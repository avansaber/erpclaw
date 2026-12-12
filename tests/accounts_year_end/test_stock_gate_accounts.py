"""The stock gate reads every inventory account, not 1300 alone.

Main Warehouse posts to 1300 Inventory; the East warehouse posts to its own
1310 Inventory - East. The gate compares the stock on hand with the sum of
both balances, and names every account it read when it refuses.
"""
from __future__ import annotations

from datetime import date

from erpclaw_core import door, ledger
from erpclaw_core import models as m

from year_end_books import (books, close_direct, ctx_of, freeze_account, lock, owner, post,  # noqa: F401
                            stock_through_door, trading_2026, year_row)


def _through(books, owner, action, fields):
    """One card through the door and approved, as the owner plays it."""
    card = door.act(books, action, fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def _locks_2026(books):
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))


def _east_open(books, owner):
    """The trading and the two warehouses, before the locks: Main holds
    1,195.00 on 1300, East holds 200.00 on 1310, so the stock is worth
    1,395.00."""
    trading_2026(books)
    stock_through_door(books, owner, "10", "119.50")
    _through(books, owner, "add_account",
             {"name": "Inventory - East", "parent": "1000", "number": "1310"})
    _through(books, owner, "change_account", {"account": "1310", "role": "stock"})
    _through(books, owner, "add_warehouse", {"name": "East", "account": "1310"})
    _through(books, owner, "record_goods_received", {
        "supplier": "Elm Bearing Foundry", "warehouse": "East",
        "lines": [{"item": "Circuit Board", "quantity": "5", "rate": "40.00"}],
        "settlement": "still_owed"})


def _east_books(books, owner):
    _east_open(books, owner)
    _locks_2026(books)


def _drop_role(books, number: str) -> None:
    """Take the role off an account by setup, as `freeze_account` freezes it."""
    with books.begin() as conn:
        ctx = ctx_of(conn)
        acc = ledger.account_by_number(ctx, number)
        conn.execute(m.account.update().where(m.account.c.id == acc["id"]).values(account_type=None))


def test_two_inventory_accounts_that_agree_pass_the_checklist(books, owner):
    _east_books(books, owner)
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["items"][7] == {"name": "stock", "pass": True, "figure": "1,395.00 = 1,395.00"}
    assert read["data"]["ready"] is True, read["text"]
    assert "Stock: pass (1,395.00 = 1,395.00)." in read["text"]


def test_two_inventory_accounts_that_agree_close_the_year(books, owner):
    _east_books(books, owner)
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row for row in card["rows"]}
    assert rows["Stock"]["value"] == "matches (1,395.00 = 1,395.00)"
    assert rows["Stock"]["amounts"] == ["1395.00", "1395.00"]
    assert door.approve(books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert year_row(books, 2026)["status"] == "closed"


def test_a_real_difference_on_the_second_account_refuses(books, owner):
    _east_open(books, owner)
    post(books, date(2026, 11, 2), "1310", "1100", "5.00")
    _locks_2026(books)
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["items"][7] == {"name": "stock", "pass": False, "figure": "1,395.00 vs 1,400.00"}
    assert read["data"]["ready"] is False
    assert read["text"].endswith("Not ready: fix 1 item(s), then close."), read["text"]
    refused = door.act(books, "close_year", {"year": 2026}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "stock_mismatch"), refused
    assert refused["text"] == ("Stock on hand is worth 1,395.00 but the inventory accounts 1300 Inventory "
                               "and 1310 Inventory - East say 1,400.00; resolve the difference, then close.")


def test_a_frozen_inventory_account_still_counts(books, owner):
    _east_open(books, owner)
    freeze_account(books, "1310")
    _locks_2026(books)
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["items"][7] == {"name": "stock", "pass": True, "figure": "1,395.00 = 1,395.00"}


def test_no_inventory_account_refuses_in_its_own_words(books, owner):
    stock_through_door(books, owner, "10", "119.50")
    _drop_role(books, "1300")
    _locks_2026(books)
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["items"][7] == {"name": "stock", "pass": False, "figure": "1,195.00 vs 0.00"}
    refused = door.act(books, "close_year", {"year": 2026}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "stock_mismatch"), refused
    assert refused["text"] == ("Stock on hand is worth 1,195.00 but no account holds the inventory role; "
                               "give your inventory account that role, then close.")


def test_one_inventory_account_that_is_not_1300_names_itself(books, owner):
    stock_through_door(books, owner, "10", "119.50")
    _through(books, owner, "add_account",
             {"name": "Inventory - East", "parent": "1000", "number": "1310"})
    _through(books, owner, "change_account", {"account": "1310", "role": "stock"})
    _drop_role(books, "1300")
    _locks_2026(books)
    read = door.act(books, "run_year_end_checklist", {"year": 2026}, owner)
    assert read["kind"] == "read", read
    assert read["data"]["items"][7] == {"name": "stock", "pass": False, "figure": "1,195.00 vs 0.00"}
    refused = door.act(books, "close_year", {"year": 2026}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "stock_mismatch"), refused
    assert refused["text"] == ("Stock on hand is worth 1,195.00 but 1310 Inventory - East says 0.00; "
                               "resolve the difference, then close.")
