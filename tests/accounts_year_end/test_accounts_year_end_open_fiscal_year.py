"""`open_fiscal_year` through the door: the card lists the year and its periods, its approval opens them, a posting in
that year works afterwards, the refusals `year_exists` and `year_gap`, and the refusals it fixes naming it as their
next action: `no_period` after the last year and `no_next_year` of `close_year`. The suite's day is
26 Oct 2026; the books hold the fiscal years 2025 to 2027."""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import administration, db, door, ledger
from erpclaw_core import models as m
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, disable_plugin
from erpclaw_core.setup import create_company

from year_end_books import (COMPANY, books, close_direct, ctx_of, delete_year, lock, owner,  # noqa: F401
                            period_statuses, post, year_row)

MONTHS_2028 = [("Jan 2028", "01 Jan 2028 to 31 Jan 2028"), ("Feb 2028", "01 Feb 2028 to 29 Feb 2028"),
               ("Mar 2028", "01 Mar 2028 to 31 Mar 2028"), ("Apr 2028", "01 Apr 2028 to 30 Apr 2028"),
               ("May 2028", "01 May 2028 to 31 May 2028"), ("Jun 2028", "01 Jun 2028 to 30 Jun 2028"),
               ("Jul 2028", "01 Jul 2028 to 31 Jul 2028"), ("Aug 2028", "01 Aug 2028 to 31 Aug 2028"),
               ("Sep 2028", "01 Sep 2028 to 30 Sep 2028"), ("Oct 2028", "01 Oct 2028 to 31 Oct 2028"),
               ("Nov 2028", "01 Nov 2028 to 30 Nov 2028"), ("Dec 2028", "01 Dec 2028 to 31 Dec 2028")]
FILLED_2028 = {"field": "year", "value": "2028", "why": "next",
               "text": "2028: you did not send year, and it is the year after 2027, the last fiscal year in the books."}
OPENED_2028 = "Opened fiscal year 2028, 01 Jan 2028 to 31 Dec 2028, with 12 periods, all open."
NO_NEXT_YEAR = "Create the next fiscal year first; it is where the year carries forward."


def labels(books) -> list[int]:
    with books.connect() as conn:
        ctx = ctx_of(conn)
        return list(conn.execute(select(m.fiscal_year.c.label).where(
            m.fiscal_year.c.company_id == ctx.company_id).order_by(m.fiscal_year.c.start_date)).scalars())


def open_by_card(books, owner, fields: dict) -> dict:
    card = door.act(books, "open_fiscal_year", fields, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    return posted


def no_cards(books) -> bool:
    with books.connect() as conn:
        return conn.execute(select(m.approval.c.id).where(m.approval.c.contract == "open_fiscal_year")).first() is None


def journal(day: str) -> dict:
    return {"date": day, "lines": [{"account": "1100", "debit": "250.00", "credit": None},
                                   {"account": "4100", "debit": None, "credit": "250.00"}]}


def test_the_card_lists_the_year_and_its_periods_and_its_approval_opens_them(books, owner):
    card = door.act(books, "open_fiscal_year", {}, owner)
    assert card["kind"] == "card", card
    assert card["title"] == "Open a fiscal year"
    assert card["fields"] == {}
    assert [(row["label"], row["value"]) for row in card["rows"]] == [
        ("Company", COMPANY), ("Year", "2028"), ("Dates", "01 Jan 2028 to 31 Dec 2028"),
        ("Periods", "12 periods, all open")] + MONTHS_2028
    assert all(row["amounts"] == [] for row in card["rows"])
    assert card["books"] == [{"text": "Nothing is posted.", "amount": None}]
    assert card["warnings"] == []
    assert card["filled_in"] == [FILLED_2028]
    assert "business_date" not in card
    assert labels(books) == [2025, 2026, 2027]  # a card changes nothing

    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == OPENED_2028
    assert posted["data"] == {"year": 2028, "from": "2028-01-01", "to": "2028-12-31", "periods": 12}
    assert posted["amounts"] == []
    assert posted["ledger"] == []  # posts nothing
    assert labels(books) == [2025, 2026, 2027, 2028]
    year = year_row(books, 2028)
    assert (year["start_date"], year["end_date"], year["status"]) == (date(2028, 1, 1), date(2028, 12, 31), "open")
    assert year["start_date"] == year_row(books, 2027)["end_date"] + timedelta(days=1)  # the day after the last ends
    assert period_statuses(books, 2028) == ["open"] * 12
    with books.connect() as conn:
        ctx = ctx_of(conn)
        assert ledger.find_period(ctx, date(2028, 2, 29))["period_no"] == 2
        assert conn.execute(select(m.posting.c.id)).first() is None
        key = conn.execute(select(m.approval.c.operation_key).where(
            m.approval.c.id == card["card_id"])).scalar_one()
        contract = REGISTRY.contracts["open_fiscal_year"]
        found = contract.find_by_operation_key(company_ctx(conn), key)
        assert found is not None and found.text == posted["text"] and found.data == posted["data"]
        assert contract.find_by_operation_key(company_ctx(conn), "unknown") is None
        audit = conn.execute(select(m.audit_log).where(m.audit_log.c.action == "open_fiscal_year")).mappings().one()
        assert (audit["document_id"], audit["approval_id"]) == (year["id"], card["card_id"])


def test_a_named_year_fills_nothing_in(books, owner):
    card = door.act(books, "open_fiscal_year", {"year": 2028}, owner)
    assert card["kind"] == "card", card
    assert card["fields"] == {"year": 2028}
    assert card["filled_in"] == []
    assert [(row["label"], row["value"]) for row in card["rows"]][1:3] == [
        ("Year", "2028"), ("Dates", "01 Jan 2028 to 31 Dec 2028")]
    assert door.approve(books, card["card_id"], card["digest"], owner)["text"] == OPENED_2028


def test_a_posting_after_the_last_year_names_the_action_and_works_once_the_year_is_open(books, owner, monkeypatch):
    with pytest.raises(Refusal) as caught:  # the ledger's own refusal
        post(books, date(2028, 1, 5), "1100", "4100", "1.00")
    assert (caught.value.code, caught.value.message) == ("no_period", "There is no accounting period for 2028-01-05.")
    assert caught.value.data == {"next_action": "open_fiscal_year"}

    monkeypatch.setenv("ERPCLAW_TODAY", "2028-01-05")
    refused = door.act(books, "record_journal", journal("2028-01-05"), owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "no_period"), refused
    assert refused["text"] == "There is no accounting period for 2028-01-05."
    assert refused["next_action"] == "open_fiscal_year"
    assert refused["choices"] == []

    opened = open_by_card(books, owner, {})
    assert opened["text"] == OPENED_2028
    card = door.act(books, "record_journal", journal("2028-01-05"), owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"].endswith("250.00 USD on 2028-01-05.")
    post(books, date(2028, 12, 31), "1100", "4100", "1.00")  # the last day of the new year
    with pytest.raises(Refusal) as caught:  # the year after it is the next to open
        post(books, date(2029, 1, 1), "1100", "4100", "1.00")
    assert caught.value.data == {"next_action": "open_fiscal_year"}


def test_an_invoice_after_the_last_year_names_the_action_and_posts_once_the_year_is_open(books, owner, monkeypatch):
    for action, fields in (("add_customer", {"name": "Hooli"}),
                           ("add_item", {"name": "Design Service", "price": "150.00", "unit": "hour",
                                         "kind": "service"})):
        card = door.act(books, action, fields, owner)
        assert card["kind"] == "card", card
        assert door.approve(books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    monkeypatch.setenv("ERPCLAW_TODAY", "2028-01-15")
    invoice = {"customer": "Hooli", "items": [{"item": "Design Service", "quantity": "3"}]}
    refused = door.act(books, "create_invoice", invoice, owner)
    assert (refused["kind"], refused["code"], refused["next_action"]) == (
        "refusal", "no_period", "open_fiscal_year"), refused
    assert refused["text"] == "There is no accounting period for 2028-01-15."

    open_by_card(books, owner, {})
    card = door.act(books, "create_invoice", invoice, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert (posted["data"]["number"], posted["data"]["total"]) == ("INV-2028-00001", "450.00")


def test_a_day_before_the_books_names_no_action(books, owner):
    with pytest.raises(Refusal) as caught:
        post(books, date(2024, 12, 31), "1100", "4100", "1.00")
    assert (caught.value.code, caught.value.data) == ("no_period", {})
    refused = door.act(books, "record_journal", journal("2020-06-15"), owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "no_period"), refused
    assert refused["text"] == "There is no accounting period for 2020-06-15."
    assert refused["next_action"] is None


def test_a_year_in_the_books_refuses_year_exists(books, owner):
    refused = door.act(books, "open_fiscal_year", {"year": 2027}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "year_exists"), refused
    assert refused["text"] == "Fiscal year 2027 is already in the books: 01 Jan 2027 to 31 Dec 2027, open."
    assert (refused["field"], refused["choices"], refused["next_action"]) == ("year", [], None)
    refused = door.act(books, "open_fiscal_year", {"year": 2025}, owner)
    assert refused["code"] == "year_exists", refused
    assert no_cards(books)

    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    refused = door.act(books, "open_fiscal_year", {"year": 2025}, owner)
    assert refused["text"] == "Fiscal year 2025 is already in the books: 01 Jan 2025 to 31 Dec 2025, closed."

    open_by_card(books, owner, {"year": 2028})
    refused = door.act(books, "open_fiscal_year", {"year": 2028}, owner)
    assert refused["code"] == "year_exists", refused
    assert labels(books) == [2025, 2026, 2027, 2028]


def test_a_year_that_is_not_the_next_refuses_year_gap(books, owner):
    for year in (2029, 2035, 2020, 2024):
        refused = door.act(books, "open_fiscal_year", {"year": year}, owner)
        assert (refused["kind"], refused["code"]) == ("refusal", "year_gap"), refused
        assert refused["text"] == "Fiscal years open one after another, without a gap: the next one is 2028."
        assert refused["field"] == "year"
        assert refused["choices"] == [{"label": "Fiscal year 2028", "fields": {"year": 2028}}]
    assert no_cards(books)
    assert labels(books) == [2025, 2026, 2027]

    open_by_card(books, owner, {"year": 2028})
    posted = open_by_card(books, owner, {"year": 2029})  # 2029 is the next one now
    assert posted["text"] == "Opened fiscal year 2029, 01 Jan 2029 to 31 Dec 2029, with 12 periods, all open."
    assert labels(books) == [2025, 2026, 2027, 2028, 2029]


def test_close_year_without_a_next_year_names_the_action_and_closes_once_it_is_open(books, owner):
    delete_year(books, 2027)
    lock(books, date(2025, 12, 31))
    close_direct(books, 2025)
    lock(books, date(2026, 12, 31))
    refused = door.act(books, "close_year", {"year": 2026}, owner)
    assert (refused["kind"], refused["code"]) == ("refusal", "no_next_year"), refused
    assert refused["text"] == NO_NEXT_YEAR
    assert refused["next_action"] == "open_fiscal_year"
    with books.connect() as conn:  # the engine's own close says the same
        trans = conn.begin()
        try:
            with pytest.raises(Refusal) as caught:
                close_direct_in(conn, 2026)
        finally:
            trans.rollback()
    assert (caught.value.code, caught.value.message) == ("no_next_year", NO_NEXT_YEAR)
    assert caught.value.data == {"next_action": "open_fiscal_year"}

    card = door.act(books, "open_fiscal_year", {}, owner)
    assert card["kind"] == "card", card
    assert card["filled_in"][0]["value"] == "2027"
    assert door.approve(books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    card = door.act(books, "close_year", {"year": 2026}, owner)
    assert card["kind"] == "card", card
    assert door.approve(books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert year_row(books, 2026)["status"] == "closed"


def close_direct_in(conn, label: int):
    ctx = ctx_of(conn)
    fy = conn.execute(select(m.fiscal_year.c.id).where(
        m.fiscal_year.c.company_id == ctx.company_id, m.fiscal_year.c.label == label)).scalar_one()
    return ledger.close_year(ctx, fy)


def test_a_default_card_made_before_another_year_opened_is_made_again(books, owner):
    card = door.act(books, "open_fiscal_year", {}, owner)
    assert card["kind"] == "card", card
    open_by_card(books, owner, {"year": 2028})  # the books change under the card
    fresh = door.approve(books, card["card_id"], card["digest"], owner)
    assert fresh["kind"] == "card" and fresh["replaces"] is True, fresh
    assert {row["label"]: row["value"] for row in fresh["rows"]}["Year"] == "2029"
    assert labels(books) == [2025, 2026, 2027, 2028]  # the stale card opened nothing
    posted = door.approve(books, fresh["card_id"], fresh["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert labels(books) == [2025, 2026, 2027, 2028, 2029]


def test_a_named_card_whose_year_opened_meanwhile_ends(books, owner):
    card = door.act(books, "open_fiscal_year", {"year": 2028}, owner)
    assert card["kind"] == "card", card
    open_by_card(books, owner, {})
    ended = door.approve(books, card["card_id"], card["digest"], owner)
    assert (ended["kind"], ended["code"]) == ("refusal", "year_exists"), ended
    assert labels(books) == [2025, 2026, 2027, 2028]


@pytest.mark.postgres_only("roles and grants")
def test_approval_needs_close_period(books, owner):
    with books.begin() as conn:
        cid = conn.execute(select(m.company.c.id)).scalar_one()
        administration.add_principal(conn, "clerk", ["view", "draft", "approve", "post"], [cid])
        administration.add_principal(conn, "closer", ["view", "draft", "approve", "post", "close_period"], [cid])
    clerk, closer = door.person(books, "clerk"), door.person(books, "closer")

    card = door.act(books, "open_fiscal_year", {}, owner)
    assert card["kind"] == "card", card
    refused = door.approve(books, card["card_id"], card["digest"], clerk)
    assert (refused["kind"], refused["code"]) == ("refusal", "forbidden"), refused
    assert "close_period" in refused["text"]
    assert labels(books) == [2025, 2026, 2027]

    card = door.act(books, "open_fiscal_year", {}, owner)
    assert card["kind"] == "card", card
    posted = door.approve(books, card["card_id"], card["digest"], closer)
    assert posted["kind"] == "posted", posted
    assert posted["approved_by"] == "closer"
    assert labels(books) == [2025, 2026, 2027, 2028]


def test_offered_only_while_the_year_end_plugin_is_on(books, owner):
    assert "open_fiscal_year" in [tool["function"]["name"] for tool in door.tools(books, owner)]
    with books.begin() as conn:
        disable_plugin(conn, "year_end")
    assert "open_fiscal_year" not in [tool["function"]["name"] for tool in door.tools(books, owner)]
    off = door.act(books, "open_fiscal_year", {}, owner)
    assert (off["kind"], off["plugin"], off["next_action"]) == ("switch_on", "year_end", "switch_on_plugin"), off
    assert labels(books) == [2025, 2026, 2027]


def test_the_tool_says_what_it_does_in_one_sentence():
    tool = REGISTRY.contracts["open_fiscal_year"].tool_schema()["function"]
    assert tool["description"] == ("Open the next fiscal year with its twelve monthly periods, so the books accept "
                                   "postings dated in it.")
    assert tool["parameters"].get("required", []) == []
    assert list(tool["parameters"]["properties"]) == ["year"]


def test_a_bad_year_is_a_field_refusal(books, owner):
    refused = door.act(books, "open_fiscal_year", {"year": "next year"}, owner)
    assert refused["kind"] == "refusal", refused
    assert refused.get("field") == "year", refused
    refused = door.act(books, "open_fiscal_year", {"year": 2028, "periods": 13}, owner)
    assert refused["kind"] == "refusal", refused
    assert no_cards(books)


@pytest.fixture
def april_books():
    """Books whose fiscal year starts in April: FY 2027 runs from 1 Apr 2026 to 31 Mar 2027."""
    eng = empty_books()
    try:
        create_company(eng, COMPANY, fy_start_month=4)
        db.mark_demo(eng, db.EVAL_MARK)
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def test_the_next_year_starts_the_day_after_the_last_one_ends(april_books):
    owner = door.person(april_books)
    assert year_row(april_books, 2027)["end_date"] == date(2027, 3, 31)
    card = door.act(april_books, "open_fiscal_year", {}, owner)
    assert card["kind"] == "card", card
    rows = [(row["label"], row["value"]) for row in card["rows"]]
    assert rows[1:4] == [("Year", "2028"), ("Dates", "01 Apr 2027 to 31 Mar 2028"), ("Periods", "12 periods, all open")]
    assert [label for label, _ in rows[4:]] == ["Apr 2027", "May 2027", "Jun 2027", "Jul 2027", "Aug 2027",
                                                "Sep 2027", "Oct 2027", "Nov 2027", "Dec 2027", "Jan 2028",
                                                "Feb 2028", "Mar 2028"]
    posted = door.approve(april_books, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted", posted
    assert posted["text"] == "Opened fiscal year 2028, 01 Apr 2027 to 31 Mar 2028, with 12 periods, all open."
    year = year_row(april_books, 2028)
    assert (year["start_date"], year["end_date"]) == (date(2027, 4, 1), date(2028, 3, 31))
    assert period_statuses(april_books, 2028) == ["open"] * 12
