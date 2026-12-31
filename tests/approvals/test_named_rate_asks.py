"""A rate a person names for one entry: the card always asks, its amount for a rule is the higher of the named
and the stored rate, and it warns when the two are more than 5 percent apart.

The demo books are in USD. The stored rate is 1 EUR = 1.10 USD; the posting limit is 100.00 USD. Figures are
worked out by hand: 9,000.00 EUR at 1.10 is 9,900.00 USD and at 0.01 it is 90.00 USD; at 0.11 it is 990.00 USD.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_core import models as m
from conftest import IS_SQLITE_RUN
from test_policy_posts import POSTED, asks, card_row, postings, set_limit

RATE_DAY = "2026-10-01"
EURO_SUPPLIER = "Eurosup"
EURO_CUSTOMER = "Euroclient"
FAR = ("The rate you named, 1 EUR = 0.01 USD, is more than 5% away from the rate stored for that day, "
       "1 EUR = 1.10 USD. This comes to 90.00 USD at the named rate and 9,900.00 USD at the stored rate.")


def _yes(engine, who: dict, card: dict) -> dict:
    out = door.approve(engine, card["card_id"], card["digest"], who)
    assert out["kind"] == "posted", out
    return out


def _do(engine, who: dict, action: str, fields: dict) -> dict:
    out = door.act(engine, action, fields, who)
    if out["kind"] == "card":
        out = _yes(engine, who, out)
    assert out["kind"] == "posted", out
    return out


def _person(engine, name: str, rights: tuple[str, ...]) -> dict:
    from test_policy_posts import person

    return person(engine, name, list(rights))


def _books(engine, owner: dict, limit: str = "100.00") -> None:
    """A supplier and a customer in EUR, the stored rate 1.10 and the posting limit."""
    _do(engine, owner, "add_supplier", {"name": EURO_SUPPLIER, "currency": "EUR"})
    _do(engine, owner, "add_customer", {"name": EURO_CUSTOMER})
    _do(engine, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.10", "date": RATE_DAY})
    set_limit(engine, owner, limit)


def _stored(engine, card: dict) -> dict:
    return json.loads(card_row(engine, card["card_id"])["card_json"])


def _bill(rate: str | None = None, amount: str = "9000.00") -> dict:
    fields = {"supplier": EURO_SUPPLIER, "lines": [{"account": "Rent", "amount": amount}]}
    return {**fields, "rate": rate} if rate else fields


def _invoice(rate: str | None = None, **extra) -> dict:
    fields = {"customer": EURO_CUSTOMER, "currency": "EUR",
              "items": [{"item": "Copper Wire", "quantity": "90", "rate": "100.00"}], **extra}
    return {**fields, "rate": rate} if rate else fields


def _named(engine, who: dict, action: str, fields: dict, amount: str) -> dict:
    """The entry with a named rate asks, states `amount` for a rule, and warns with both rates."""
    card = asks(engine, who, action, fields)
    stored = _stored(engine, card)
    assert stored["needs"]["amount"] == amount, stored["needs"]
    assert stored["policy_class"] == "ask"
    assert FAR in stored["warnings"], stored["warnings"]
    return card


@pytest.mark.postgres_only("more than one person in one books file")
def test_a_named_rate_asks_and_counts_at_the_stored_rate(engine):
    """The steps: a bookkeeper's bill of 9,000.00 EUR asks (9,900.00 USD); the same bill at the rate 0.01
    asks too, states 9,900.00 for a rule and warns with 0.01 and 1.10, 90.00 and 9,900.00 USD. The same for an
    invoice and for a payment of an open invoice. With a rule "bills from 1,000.00 wait for the owner" and the
    limit 0.00, a manager's bill at 0.11 (990.00 USD) waits for the owner: his own Yes is refused."""
    owner = door.person(engine)
    ben = _person(engine, "Ben", ("view", "draft"))
    _books(engine, owner)

    plain = asks(engine, ben, "record_bill", _bill())
    assert _stored(engine, plain)["needs"] == {"amount": "9900.00"}
    _named(engine, ben, "record_bill", _bill("0.01"), "9900.00")
    _named(engine, ben, "create_invoice", _invoice("0.01"), "9900.00")
    number = _do(engine, owner, "create_invoice", _invoice())["data"]["number"]
    _named(engine, ben, "record_payment",
           {"invoice": number, "amount": "9000.00", "currency": "EUR", "rate": "0.01"}, "9900.00")

    set_limit(engine, owner, "0.00")
    _do(engine, owner, "set_approval_rule", {"document": "record_bill", "from_amount": "1000.00",
                                             "approver": "owner"})
    max_ = _person(engine, "Max", ("view", "draft", "approve", "post", "reverse", "close_period", "export"))
    card = asks(engine, max_, "record_bill", _bill("0.11"))
    needs = _stored(engine, card)["needs"]
    assert needs == {"amount": "9900.00", "approvers": [owner["id"]], "waits_for": "the owner (bills from 1,000.00)"}
    before = postings(engine)
    out = door.approve(engine, card["card_id"], card["digest"], max_)
    assert (out["kind"], out["code"]) == ("refusal", "forbidden"), out
    assert postings(engine) == before
    _yes(engine, owner, card)


def test_the_owners_own_entry_at_a_named_rate_asks(engine):
    """Within the limit of 100.00 the owner's bill, invoice, payment in and payment out at a named rate each ask,
    and none posts before a Yes; with no rate named, a bill of 88.00 USD posts at once. A rate equal to the stored
    one asks too, with no warning."""
    owner = door.person(engine)
    _books(engine, owner)
    posts = door.act(engine, "record_bill", _bill(amount="80.00"), owner)
    assert (posts["kind"], POSTED in posts["text"]) == ("posted", True), posts

    _named(engine, owner, "record_bill", _bill("0.01"), "9900.00")
    _named(engine, owner, "create_invoice", _invoice("0.01"), "9900.00")
    _do(engine, owner, "record_bill", _bill())
    card = _named(engine, owner, "pay_supplier",
                  {"supplier": EURO_SUPPLIER, "amount": "9000.00", "currency": "EUR", "rate": "0.01"}, "9900.00")
    _yes(engine, owner, card)  # the Yes rechecks the card with the same rule
    number = _do(engine, owner, "create_invoice", _invoice())["data"]["number"]
    _named(engine, owner, "record_payment",
           {"invoice": number, "amount": "9000.00", "currency": "EUR", "rate": "0.01"}, "9900.00")
    same = asks(engine, owner, "record_bill", _bill("1.10", amount="50.00"))
    stored = _stored(engine, same)
    assert stored["needs"] == {"amount": "55.00"} and stored["policy_class"] == "ask"
    assert not any("rate you named" in w for w in stored["warnings"])


def test_a_revaluation_at_a_named_rate_counts_the_stored_one(engine):
    """A bill of 9,000.00 EUR on 15 Sep at 1.10 is 9,900.00 USD. At the end of September the stored rate is 1.20:
    the revaluation at the named rate 1.15 comes to 450.00, at the stored rate to 900.00, and it states 900.00."""
    owner = door.person(engine)
    _books(engine, owner)
    _do(engine, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.10", "date": "2026-09-01"})
    _do(engine, owner, "set_exchange_rate", {"currency": "EUR", "rate": "1.20", "date": "2026-09-30"})
    _do(engine, owner, "record_bill", {**_bill(), "date": "2026-09-15"})
    card = asks(engine, owner, "revalue_open_balances",
                {"as_of": "2026-09-30", "rates": [{"currency": "EUR", "rate": "1.15"}]})
    stored = _stored(engine, card)
    assert stored["needs"] == {"amount": "900.00"} and stored["policy_class"] == "ask"
    assert not any("rate you named" in w for w in stored["warnings"])


def test_a_draft_at_a_named_rate_asks_at_its_submit(engine):
    """A draft invoice and a draft bill at the rate 0.01 ask when they are made, and again at their submit: the
    submit states 9,900.00 for a rule and warns, though the draft posts 90.00 USD."""
    owner = door.person(engine)
    _books(engine, owner)
    card = _named(engine, owner, "create_invoice", _invoice("0.01", submit=False), "9900.00")
    number = _yes(engine, owner, card)["data"]["number"]
    _named(engine, owner, "submit_invoice", {"invoice": number}, "9900.00")
    card = _named(engine, owner, "record_bill", {**_bill("0.01"), "submit": False}, "9900.00")
    number = _yes(engine, owner, card)["data"]["number"]
    _named(engine, owner, "submit_bill", {"bill": number}, "9900.00")


def test_no_stored_rate_counts_the_named_one_and_still_asks(engine):
    """With no rate stored for GBP, a bill of 50.00 GBP at 1.20 states 60.00 and asks, with no warning."""
    owner = door.person(engine)
    _do(engine, owner, "add_supplier", {"name": "Londonsup", "currency": "GBP"})
    set_limit(engine, owner, "100.00")
    card = asks(engine, owner, "record_bill", {"supplier": "Londonsup", "rate": "1.20",
                                               "lines": [{"account": "Rent", "amount": "50.00"}]})
    stored = _stored(engine, card)
    assert stored["needs"] == {"amount": "60.00"} and stored["policy_class"] == "ask"
    assert not any("rate you named" in w for w in stored["warnings"])


def test_storing_a_rate_always_asks(engine):
    """With a limit of 100,000.00 the owner's own rate card still asks."""
    owner = door.person(engine)
    set_limit(engine, owner, "100000.00")
    card = asks(engine, owner, "set_exchange_rate", {"currency": "EUR", "rate": "0.01", "date": RATE_DAY})
    assert card["approvable"] is True


def test_undo_then_the_same_bill_at_a_named_rate_asks_again(engine):
    """A bill at 0.01, approved, then cancelled: the same bill again asks with the same amount and warning."""
    owner = door.person(engine)
    _books(engine, owner)
    card = _named(engine, owner, "record_bill", _bill("0.01"), "9900.00")
    number = _yes(engine, owner, card)["data"]["number"]
    _do(engine, owner, "cancel_bill", {"bill": number})
    _named(engine, owner, "record_bill", _bill("0.01"), "9900.00")
    with engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(m.approval).where(
            m.approval.c.status == "pending", m.approval.c.contract == "record_bill")).scalar_one() == 1


def test_an_entry_the_books_refuse_at_the_stored_rate_is_refused_at_a_named_rate(engine):
    """A budget for Rent of 6,000.00 a month that stops spending over it; the rule "bills from 1,000.00 wait for
    the owner" and the limit 0.00. Max's bill of 9,000.00 EUR at the rate 0.11 (990.00 USD) is 9,900.00 USD at the
    stored rate, over the budget: it is refused with the budget's words, and nothing posts."""
    from approvals.test_rule_bands import MANAGER, _person as seeded

    owner = door.person(engine)
    max_ = seeded(engine, "Max", MANAGER)
    _books(engine, owner, "0.00")
    _do(engine, owner, "set_budget", {"account": "Rent", "year": 2026, "year_amount": "72000.00", "action": "stop"})
    _do(engine, owner, "set_approval_rule", {"document": "record_bill", "from_amount": "1000.00",
                                             "approver": "owner"})
    before = postings(engine)
    out = door.act(engine, "record_bill", _bill("0.11"), max_)
    assert out["kind"] == "refusal", out
    assert "budget" in out["text"], out
    assert postings(engine) == before


def test_a_named_rate_above_the_stored_one_counts_at_the_named_rate(engine):
    """A bill of 9,000.00 EUR at the rate 1.50 is 13,500.00 USD; at the stored rate 1.10 it is 9,900.00 USD. The
    card states 13,500.00 for a rule, asks, and warns with both."""
    owner = door.person(engine)
    _books(engine, owner)
    card = asks(engine, owner, "record_bill", _bill("1.50"))
    stored = _stored(engine, card)
    assert stored["needs"]["amount"] == "13500.00" and stored["policy_class"] == "ask"
    assert ("The rate you named, 1 EUR = 1.50 USD, is more than 5% away from the rate stored for that day, "
            "1 EUR = 1.10 USD. This comes to 13,500.00 USD at the named rate and 9,900.00 USD at the stored "
            "rate.") in stored["warnings"], stored["warnings"]
