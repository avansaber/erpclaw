"""The account of a deposit when none is sent: the account named for customer deposits; else the account of the last
deposit of these books that stands; else the account for money that came in before the work; else the question.

Stark Manufacturing in USD, today is 2026-11-17, every deposit posted through the door."""
from __future__ import annotations

import pytest

from erpclaw_core import db, door, setup
from erpclaw_core import models as m

from conftest import drop_everything, empty_books
from deposit_books import books  # noqa: F401 - the fixture
from deposit_books import (QUOTE, TODAY, D, act, approve, balance, invoice, play, quote, refused, rows)

BACK = "2026-11-21"


@pytest.fixture
def usa_books(monkeypatch):
    """Books set up with the chart of the US app: 2160 Unearned Revenue, and no account of customer deposits."""
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        play(eng, owner, "set_up_company",
             {"name": "Stark Manufacturing", "currency": "USD", "country": "US", "fiscal_year_start_month": 1,
              "date_order": "MDY", "time_zone": "UTC", "books_start": "2025-01-01"}, "2025-01-01", monkeypatch)
        play(eng, owner, "add_customer", {"name": "Bright Dental"}, "2025-01-01", monkeypatch)
        play(eng, owner, "add_item", {"name": "refit", "price": "2000.00", "unit": "each", "kind": "service"},
             "2025-01-01", monkeypatch)
        monkeypatch.setenv("ERPCLAW_TODAY", TODAY)
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rename(eng, number, name) -> None:
    with eng.begin() as conn:
        conn.execute(m.account.update().where(m.account.c.number == number).values(name=name))


def _freeze(eng, number) -> None:
    with eng.begin() as conn:
        conn.execute(m.account.update().where(m.account.c.number == number).values(frozen=True))


def _why(card) -> list[dict]:
    return [f for f in card["filled_in"] if f["field"] == "account"]


def _credit(eng, owner, monkeypatch, number) -> None:
    approve(eng, owner, act(eng, owner, "create_credit_note", {"invoice": number, "everything": True,
                                                              "refund_from": "1100"}, BACK, monkeypatch))


def test_the_chart_of_the_usa_app_takes_unearned_revenue_and_says_why(usa_books, monkeypatch):
    eng, owner = usa_books
    quote(eng, owner, monkeypatch)
    card = act(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "20"}, TODAY, monkeypatch)
    assert ("Account", "2160 Unearned Revenue") in rows(card), card
    assert _why(card) == [{
        "field": "account", "value": "2160", "why": "money_before_work",
        "text": "2160 Unearned Revenue: you did not send account, so the deposit goes to the account for money that "
                "came in before the work."}]
    approve(eng, owner, card)
    assert balance(eng, "2160") == D("-400.00")


def test_the_account_of_customer_deposits_still_comes_first(books, monkeypatch):
    eng, owner = books  # 2160 Customer Deposits, and the account for money before the work as well
    play(eng, owner, "add_account", {"name": "Unearned Revenue", "parent": "2000", "number": "2170"}, TODAY,
         monkeypatch)
    quote(eng, owner, monkeypatch)
    card = act(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "20"}, TODAY, monkeypatch)
    assert ("Account", "2160 Customer Deposits") in rows(card)
    assert _why(card)[0]["why"] == "default_account"
    assert _why(card)[0]["text"] == ("2160 Customer Deposits: you did not send account, so the deposit goes to the "
                                     "account of customer deposits.")


def test_a_second_deposit_goes_where_the_first_one_was_answered(books, monkeypatch):
    eng, owner = books
    _rename(eng, "2160", "Anticipos")  # a chart in another language: no name that the engine knows
    play(eng, owner, "add_account", {"name": "Reservas", "parent": "2000", "number": "2165"}, TODAY, monkeypatch)
    quote(eng, owner, monkeypatch)
    asked = refused(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "20"}, TODAY, monkeypatch)
    assert asked["code"] == "deposit_account_needed", asked
    first = play(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "20", "account": "2165"}, TODAY,
                 monkeypatch)["data"]["number"]
    card = act(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "10"}, TODAY, monkeypatch)
    assert ("Account", "2165 Reservas") in rows(card), card
    assert _why(card) == [{
        "field": "account", "value": "2165", "why": "last_deposit_account",
        "text": f"2165 Reservas: you did not send account, so the deposit goes to the same account as the last "
                f"one, {first}."}]
    second = approve(eng, owner, card)["data"]["number"]
    assert balance(eng, "2165") == D("-600.00") and balance(eng, "2160") == D("0.00")
    third = act(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "5"}, TODAY, monkeypatch)
    assert _why(third)[0]["text"].endswith(f"the same account as the last one, {second}.")
    other = act(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "5", "account": "2160"}, TODAY,
                monkeypatch)
    assert _why(other) == []  # an account that was sent is not told as filled in


def test_a_last_deposit_that_was_credited_does_not_stand_so_the_one_before_it_counts(books, monkeypatch):
    eng, owner = books
    _rename(eng, "2160", "Anticipos")
    play(eng, owner, "add_account", {"name": "Reservas", "parent": "2000", "number": "2165"}, TODAY, monkeypatch)
    quote(eng, owner, monkeypatch)
    first = play(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "10", "account": "2160"}, TODAY,
                 monkeypatch)["data"]["number"]
    second = play(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "10", "account": "2165"}, TODAY,
                  monkeypatch)["data"]["number"]
    _credit(eng, owner, monkeypatch, second)
    assert invoice(eng, second)["status"] == "credited"
    card = act(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "10"}, BACK, monkeypatch)
    assert ("Account", "2160 Anticipos") in rows(card), card
    assert _why(card)[0]["text"].endswith(f"the same account as the last one, {first}.")
    _credit(eng, owner, monkeypatch, first)  # no deposit stands now: the question, as before
    no = refused(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "10"}, BACK, monkeypatch)
    assert no["code"] == "deposit_account_needed", no


def test_the_last_deposit_that_was_credited_leaves_unearned_revenue_when_it_is_the_only_one(usa_books, monkeypatch):
    eng, owner = usa_books
    quote(eng, owner, monkeypatch)
    play(eng, owner, "add_account", {"name": "Advance Payments", "parent": "2000", "number": "2165"}, TODAY,
         monkeypatch)
    only = play(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "10", "account": "2165"}, TODAY,
                monkeypatch)["data"]["number"]
    _credit(eng, owner, monkeypatch, only)
    card = act(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "10"}, BACK, monkeypatch)
    assert ("Account", "2160 Unearned Revenue") in rows(card), card
    assert _why(card)[0]["why"] == "money_before_work"


def test_an_account_that_was_frozen_since_is_not_the_account_of_the_last_deposit(usa_books, monkeypatch):
    eng, owner = usa_books
    quote(eng, owner, monkeypatch)
    play(eng, owner, "add_account", {"name": "Advance Payments", "parent": "2000", "number": "2165"}, TODAY,
         monkeypatch)
    play(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "10", "account": "2165"}, TODAY, monkeypatch)
    card = act(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "10"}, TODAY, monkeypatch)
    assert ("Account", "2165 Advance Payments") in rows(card), card  # not frozen yet: the last one
    _freeze(eng, "2165")
    card = act(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "10"}, TODAY, monkeypatch)
    assert ("Account", "2160 Unearned Revenue") in rows(card), card
    assert _why(card)[0]["why"] == "money_before_work"
    _freeze(eng, "2160")
    no = refused(eng, owner, "request_deposit", {"estimate": QUOTE, "percent": "10"}, TODAY, monkeypatch)
    assert no["code"] == "deposit_account_needed", no
