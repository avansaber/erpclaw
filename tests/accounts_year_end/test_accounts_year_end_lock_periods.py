"""`lock_periods` through the door: the card lists the periods, its approval locks them, the refusals, the rights,
and `close_year` after it. The suite's day is 26 Oct 2026; the books hold the fiscal years 2025 to 2027."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from erpclaw_core import administration, door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, disable_plugin

from year_end_books import (COMPANY, books, ctx_of, lock, owner, period_statuses, post,  # noqa: F401
                            trading_2026, year_row)

MONTHS_2025 = ["Jan 2025", "Feb 2025", "Mar 2025", "Apr 2025", "May 2025", "Jun 2025", "Jul 2025", "Aug 2025",
               "Sep 2025", "Oct 2025", "Nov 2025", "Dec 2025"]
WARNING = "Nothing can be posted into a locked period, and no action unlocks it."


def lock_by_card(books, owner, through: str) -> dict:
    card = door.act(books, "lock_periods", {"through": through}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def all_statuses(books) -> dict[int, list[str]]:
    return {label: period_statuses(books, label) for label in (2025, 2026, 2027)}


def set_status(books, start: date, status: str) -> None:
    """One period's status through the ledger, as setup for a gap (no action reopens a period)."""
    with books.begin() as conn:
        ctx = ctx_of(conn)
        pid = conn.execute(select(m.fiscal_period.c.id).where(
            m.fiscal_period.c.company_id == ctx.company_id, m.fiscal_period.c.start_date == start)).scalar_one()
        ledger.set_period_status(ctx, pid, status)


def engine_refusal(books, through: date) -> Refusal:
    """What the engine's own `lock_through` says for the same books, its writes rolled back."""
    with books.connect() as conn:
        trans = conn.begin()
        try:
            with pytest.raises(Refusal) as caught:
                ledger.lock_through(ctx_of(conn), through)
        finally:
            trans.rollback()
    return caught.value


def test_the_card_lists_the_periods_and_its_approval_locks_them(books, owner):
    card = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Lock periods"
    assert card["fields"] == {"through": "2025-12-31"}
    assert [(row["label"], row["value"]) for row in card["rows"]] == [
        ("Company", COMPANY), ("Through", "31 Dec 2025"),
        ("Periods", "12 periods to lock, 01 Jan 2025 to 31 Dec 2025"),
        ("Jan 2025", "01 Jan 2025 to 31 Jan 2025"), ("Feb 2025", "01 Feb 2025 to 28 Feb 2025"),
        ("Mar 2025", "01 Mar 2025 to 31 Mar 2025"), ("Apr 2025", "01 Apr 2025 to 30 Apr 2025"),
        ("May 2025", "01 May 2025 to 31 May 2025"), ("Jun 2025", "01 Jun 2025 to 30 Jun 2025"),
        ("Jul 2025", "01 Jul 2025 to 31 Jul 2025"), ("Aug 2025", "01 Aug 2025 to 31 Aug 2025"),
        ("Sep 2025", "01 Sep 2025 to 30 Sep 2025"), ("Oct 2025", "01 Oct 2025 to 31 Oct 2025"),
        ("Nov 2025", "01 Nov 2025 to 30 Nov 2025"), ("Dec 2025", "01 Dec 2025 to 31 Dec 2025")]
    assert all(row["amounts"] == [] for row in card["rows"])
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    assert card["warnings"] == [WARNING]
    assert card["filled_in"] == []
    assert "business_date" not in card
    assert all_statuses(books)[2025] == ["open"] * 12  # a card changes nothing

    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == ("Locked 12 periods, 01 Jan 2025 to 31 Dec 2025. "
                              "The books are locked through 31 Dec 2025.")
    assert posted["data"] == {"through": "2025-12-31", "locked": 12}
    assert posted["amounts"] == []
    assert posted["ledger"] == []  # posts nothing
    assert all_statuses(books) == {2025: ["locked"] * 12, 2026: ["open"] * 12, 2027: ["open"] * 12}

    with books.connect() as conn:
        key = conn.execute(select(m.approval.c.operation_key).where(
            m.approval.c.id == card["card_id"])).scalar_one()
        contract = REGISTRY.contracts["lock_periods"]
        found = contract.find_by_operation_key(company_ctx(conn), key)
        assert found is not None and found.text == posted["text"] and found.data == posted["data"]
        assert contract.find_by_operation_key(company_ctx(conn), "unknown") is None

    # The lock date: nothing on or before the day posts now; the next day still does
    with pytest.raises(Refusal) as caught:
        post(books, date(2025, 12, 31), "1100", "4100", "1.00")
    assert caught.value.code == "period_closed"
    post(books, date(2026, 1, 1), "1100", "4100", "1.00")


def test_a_lock_takes_only_the_open_periods_up_to_the_day(books, owner):
    lock(books, date(2025, 6, 30))
    card = door.act(books, "lock_periods", {"through": "2026-09-30"}, owner)
    assert card["kind"] == "card", card
    rows = [(row["label"], row["value"]) for row in card["rows"]]
    assert rows[1:3] == [("Through", "30 Sep 2026"), ("Periods", "15 periods to lock, 01 Jul 2025 to 30 Sep 2026")]
    assert [label for label, _ in rows[3:]] == MONTHS_2025[6:] + [
        "Jan 2026", "Feb 2026", "Mar 2026", "Apr 2026", "May 2026", "Jun 2026", "Jul 2026", "Aug 2026", "Sep 2026"]
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == ("Locked 15 periods, 01 Jul 2025 to 30 Sep 2026. "
                              "The books are locked through 30 Sep 2026.")
    assert all_statuses(books) == {2025: ["locked"] * 12, 2026: ["locked"] * 9 + ["open"] * 3,
                                   2027: ["open"] * 12}


def test_one_period_reads_as_one(books, owner):
    lock(books, date(2025, 12, 31))
    card = door.act(books, "lock_periods", {"through": "2026-01-31"}, owner)
    assert card["kind"] == "card", card
    assert [(row["label"], row["value"]) for row in card["rows"]][2:] == [
        ("Periods", "1 period to lock, 01 Jan 2026 to 31 Jan 2026"), ("Jan 2026", "01 Jan 2026 to 31 Jan 2026")]
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["text"] == "Locked 1 period, 01 Jan 2026 to 31 Jan 2026. The books are locked through 31 Jan 2026."


def test_a_day_in_the_future_refuses(books, owner):
    refused = door.act(books, "lock_periods", {"through": "2026-10-31"}, owner)  # a period end, after today
    assert (refused["kind"], refused["code"]) == ("refusal", "future_date"), refused
    assert refused["text"] == "31 Oct 2026 is in the future; the books lock only through today or an earlier day."
    refused = door.act(books, "lock_periods", {"through": "2027-12-31"}, owner)
    assert refused["code"] == "future_date", refused
    assert all_statuses(books) == {label: ["open"] * 12 for label in (2025, 2026, 2027)}
    with books.connect() as conn:
        assert conn.execute(select(m.approval.c.id).where(m.approval.c.contract == "lock_periods")).first() is None


def test_a_day_that_ends_no_period_refuses_with_the_engine_sentence(books, owner):
    refused = door.act(books, "lock_periods", {"through": "2026-09-15"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "freeze_not_period_end"), refused
    assert refused["text"] == ("The books freeze through the end of a period: through 30 September 2026, "
                               "the end of that period, or through 31 August 2026.")
    engine = engine_refusal(books, date(2026, 9, 15))
    assert (engine.code, engine.message) == (refused["code"], refused["text"])  # lock_through's own
    assert all_statuses(books)[2026] == ["open"] * 12


def test_a_day_that_ends_no_period_offers_no_period_end_in_the_future(books, owner):
    refused = door.act(books, "lock_periods", {"through": "2026-10-15"}, owner)  # October ends after today
    assert refused["code"] == "freeze_not_period_end", refused
    assert refused["text"] == "The books freeze through the end of a period: through 30 September 2026."


def test_a_day_before_the_books_has_no_period(books, owner):
    refused = door.act(books, "lock_periods", {"through": "2020-12-31"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "no_period"), refused
    assert refused["text"] == "There is no accounting period for 2020-12-31."
    engine = engine_refusal(books, date(2020, 12, 31))
    assert (engine.code, engine.message) == (refused["code"], refused["text"])


def test_a_gap_refuses_with_the_engine_sentence(books, owner):
    lock(books, date(2025, 3, 31))
    set_status(books, date(2025, 6, 1), "locked")  # April and May open before a locked June
    before = all_statuses(books)
    refused = door.act(books, "lock_periods", {"through": "2025-04-30"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "freeze_gap"), refused
    assert refused["text"] == ("That freeze would leave an open period before a locked one; "
                               "locks run forward in order.")
    engine = engine_refusal(books, date(2025, 4, 30))
    assert (engine.code, engine.message) == (refused["code"], refused["text"])
    assert all_statuses(books) == before
    # locking through the locked period closes the gap
    posted = lock_by_card(books, owner, "2025-06-30")
    assert posted["data"] == {"through": "2025-06-30", "locked": 2}
    assert period_statuses(books, 2025) == ["locked"] * 6 + ["open"] * 6


def test_nothing_left_to_lock_refuses(books, owner):
    lock_by_card(books, owner, "2025-12-31")
    refused = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "nothing_to_lock"), refused
    assert refused["text"] == "Every period through 31 Dec 2025 is already locked or closed; nothing is left to lock."
    refused = door.act(books, "lock_periods", {"through": "2025-06-30"}, owner)
    assert refused["code"] == "nothing_to_lock", refused


def test_a_closed_year_has_nothing_to_lock(books, owner):
    lock_by_card(books, owner, "2025-12-31")
    card = door.act(books, "close_year", {"year": 2025}, owner)
    assert door.approve(books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    refused = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert refused["code"] == "nothing_to_lock", refused
    posted = lock_by_card(books, owner, "2026-03-31")  # closed, then locked, then open: no gap
    assert posted["data"] == {"through": "2026-03-31", "locked": 3}
    assert period_statuses(books, 2025) == ["closed"] * 12


def test_close_year_after_lock_periods_passes_its_periods_gate(books, owner, monkeypatch):
    trading_2026(books)
    checklist = door.act(books, "run_year_end_checklist", {"year": 2025}, owner)
    assert checklist["data"]["items"][1] == {"name": "periods", "pass": False, "figure": "0 of 12"}
    refused = door.act(books, "close_year", {"year": 2025}, owner)
    assert refused["code"] == "periods_not_locked", refused

    lock_by_card(books, owner, "2025-12-31")
    checklist = door.act(books, "run_year_end_checklist", {"year": 2025}, owner)
    assert checklist["data"]["items"][1] == {"name": "periods", "pass": True, "figure": "12 of 12"}
    assert checklist["data"]["ready"] is True
    card = door.act(books, "close_year", {"year": 2025}, owner)
    assert card["kind"] == "card", card
    assert {row["label"]: row["value"] for row in card["rows"]}["Periods"] == "12 of 12 locked"
    assert door.approve(books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert year_row(books, 2025)["status"] == "closed"

    # part of 2026 locked: the gate still names the first open period
    lock_by_card(books, owner, "2026-09-30")
    refused = door.act(books, "close_year", {"year": 2026}, owner)
    assert refused["code"] == "periods_not_locked", refused
    assert refused["text"] == "Lock every period of the year first: the period starting 01 Oct 2026 is open."

    # after the year has ended, the rest of 2026 locks and the year closes
    monkeypatch.setenv("ERPCLAW_TODAY", "2027-01-15")
    posted = lock_by_card(books, owner, "2026-12-31")
    assert posted["data"] == {"through": "2026-12-31", "locked": 3}
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    rows = {row["label"]: row["value"] for row in card["rows"]}
    assert rows["Periods"] == "12 of 12 locked"
    assert rows["Net"] == "Profit 20,000.00 to 3100 Retained Earnings"
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"year": 2026, "net": "20000.00"}


def test_a_card_made_before_another_lock_is_made_again(books, owner):
    card = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert card["kind"] == "card", card
    lock(books, date(2025, 6, 30))  # the books change under the card
    fresh = door.approve(books, card["card_id"], card["digest"], owner)
    assert fresh["kind"] == "card" and fresh["replaces"] is True, fresh
    assert {row["label"]: row["value"] for row in fresh["rows"]}["Periods"] == (
        "6 periods to lock, 01 Jul 2025 to 31 Dec 2025")
    assert period_statuses(books, 2025) == ["locked"] * 6 + ["open"] * 6  # the stale card locked nothing
    posted = door.approve(books, fresh["card_id"], fresh["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["data"] == {"through": "2025-12-31", "locked": 6}


def test_a_card_whose_periods_were_all_locked_meanwhile_ends(books, owner):
    card = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert card["kind"] == "card", card
    lock(books, date(2025, 12, 31))
    ended = door.approve(books, card["card_id"], card["digest"], owner)
    assert (ended["kind"], ended["code"]) == ("refusal", "nothing_to_lock"), ended


@pytest.mark.postgres_only("roles and grants")
def test_approval_needs_close_period(books, owner):
    with books.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "clerk", ["view", "draft", "approve", "post"], [cid])
        administration.add_principal(conn, "closer", ["view", "draft", "approve", "post", "close_period"], [cid])
    clerk, closer = door.person(books, "clerk"), door.person(books, "closer")

    card = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert card["kind"] == "card", card
    refused = door.approve(books, card["card_id"], card["digest"], clerk)
    assert (refused["kind"], refused["code"]) == ("refusal", "forbidden"), refused
    assert "close_period" in refused["text"]
    assert period_statuses(books, 2025) == ["open"] * 12

    card = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], closer)
    assert posted["kind"] == "posted", posted
    assert posted["approved_by"] == "closer"
    assert period_statuses(books, 2025) == ["locked"] * 12


def test_offered_only_while_the_year_end_plugin_is_on(books, owner):
    names = [tool["function"]["name"] for tool in door.tools(books, owner)]
    assert "lock_periods" in names
    with books.begin() as conn:
        disable_plugin(conn, "year_end")
    assert "lock_periods" not in [tool["function"]["name"] for tool in door.tools(books, owner)]
    off = door.act(books, "lock_periods", {"through": "2025-12-31"}, owner)
    assert (off["kind"], off["plugin"], off["next_action"]) == ("switch_on", "year_end", "switch_on_plugin"), off
    assert period_statuses(books, 2025) == ["open"] * 12


def test_the_tool_says_what_it_does_in_one_sentence():
    tool = REGISTRY.contracts["lock_periods"].tool_schema()["function"]
    assert tool["description"] == ("Lock every open accounting period that ends on or before the given day, so "
                                   "nothing more can be posted into it.")
    assert tool["parameters"]["required"] == ["through"]
    assert list(tool["parameters"]["properties"]) == ["through"]


def test_a_bad_day_is_a_field_refusal(books, owner):
    refused = door.act(books, "lock_periods", {"through": "end of year"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused.get("field") == "through", refused
    refused = door.act(books, "lock_periods", {}, owner)
    assert refused["kind"] == "refusal" and refused.get("field") == "through", refused
    with books.connect() as conn:
        assert conn.execute(select(m.posting.c.id)).first() is None
