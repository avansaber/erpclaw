"""A rate typed far from its base waits for the owner.

The demo books are in USD and today is 26 Oct 2026. The owner stores 1 EUR = 1.10 USD from 1 Oct 2026. Max is a
manager: he may approve a rate card, but not one that waits for the owner. The base of a typed rate is the reference
rate of that day when the exchange rates app gives one, else the last rate stored on that day or before it. A rate
more than 5% away from its base, or with no base at all, waits for the owner; a rate taken from the reference does
not wait.
"""
from __future__ import annotations

import json

from erpclaw_core import door, plugins
from conftest import IS_SQLITE_RUN
from approvals.test_rule_bands import MANAGER, _person
from approvals.test_rule_kinds import _max_refused, _needs

OWNER_ONLY = {"rights": ["administer_users"]}
REPLY = {"amount": 1.0, "base": "EUR", "date": "2026-10-23", "rates": {"USD": 1.08}}


def _yes(engine, who: dict, card: dict) -> dict:
    out = door.approve(engine, card["card_id"], card["digest"], who)
    assert out["kind"] == "posted", out
    return out


def _rate(engine, who: dict, fields: dict) -> dict:
    card = door.act(engine, "set_exchange_rate", fields, who)
    assert card["kind"] == "card", card
    return card


def _books(engine) -> tuple[dict, dict]:
    owner = door.person(engine)
    max_ = _person(engine, "Max", MANAGER)
    _yes(engine, owner, _rate(engine, owner, {"currency": "EUR", "rate": "1.10", "date": "2026-10-01"}))
    return owner, max_


def _waits_for_owner(engine, card: dict, max_: dict) -> None:
    assert _needs(engine, card) == OWNER_ONLY, card
    assert card["approvable"] is False, card
    _max_refused(engine, card, max_)


def _posts_for_max(engine, card: dict, max_: dict, owner: dict) -> None:
    assert _needs(engine, card) == {}, card
    assert not card["warnings"], card
    _yes(engine, owner if IS_SQLITE_RUN else max_, card)  # file books: only the owner says Yes at the door


def _replies(engine, tmp_path, monkeypatch, reply: dict) -> None:
    """The exchange rates app on, and Frankfurter's answer for the latest EUR rate in USD held fixed."""
    folder = tmp_path / "replay" / "api.frankfurter.dev"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "EUR-USD-latest.json").write_text(json.dumps(reply), encoding="utf-8")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    with engine.begin() as conn:
        if "exchange_rates" not in plugins.enabled_plugins(conn):
            plugins.enable_plugin(conn, "exchange_rates")


def test_a_rate_far_from_the_stored_one_waits_for_the_owner(engine):
    """Max types 0.11 against the stored 1.10: the card says why it waits, it waits for the owner, and his own Yes
    is refused. The owner's Yes stores it."""
    owner, max_ = _books(engine)
    card = _rate(engine, max_, {"currency": "EUR", "rate": "0.11"})
    assert card["warnings"] == ["The rate is 90% below the rate stored from 1 Oct 2026, 1 EUR = 1.1 USD, so this "
                                "card waits for the owner."], card
    _waits_for_owner(engine, card, max_)
    assert _yes(engine, owner, card)["data"]["rate"] == "0.11"


def test_a_rate_near_the_stored_one_does_not_wait(engine):
    """Max types 1.12 against the stored 1.10, 1.8% away: no wait, and his own Yes stores it. Then 1.20 for the same
    day against that 1.12 waits."""
    owner, max_ = _books(engine)
    _posts_for_max(engine, _rate(engine, max_, {"currency": "EUR", "rate": "1.12"}), max_, owner)
    card = _rate(engine, max_, {"currency": "EUR", "rate": "1.20"})
    assert card["warnings"] == ["The rate is 7.1% above the rate stored from 26 Oct 2026, 1 EUR = 1.12 USD, so "
                                "this card waits for the owner."], card
    _waits_for_owner(engine, card, max_)


def test_the_first_rate_of_a_currency_waits_for_the_owner(engine):
    """No GBP rate is stored and the exchange rates app is off: Max's 1.30 has no base and waits."""
    owner, max_ = _books(engine)
    card = _rate(engine, max_, {"currency": "GBP", "rate": "1.30"})
    assert card["warnings"] == ["No rate is stored for GBP on or before 26 Oct 2026 and there is no reference rate "
                                "to compare with, so this card waits for the owner."], card
    _waits_for_owner(engine, card, max_)
    own = _rate(engine, owner, {"currency": "GBP", "rate": "1.30"})
    assert own["warnings"] == [] and own["approvable"] is True, own  # the owner's own card reads as before
    assert _yes(engine, owner, own)["data"]["rate"] == "1.3"


def test_the_reference_rate_is_the_base_and_a_taken_reference_does_not_wait(engine, tmp_path, monkeypatch):
    """The reference of 23 Oct 2026 is 1.08. Max's card with no rate takes it and does not wait. His 1.13 is 4.6%
    from the reference (2.7% from the stored 1.10) and does not wait; his 1.14 is 5.6% from it and waits. At the
    Yes the reference is read from the card: a new answer of 0.50 from outside changes nothing."""
    owner, max_ = _books(engine)
    _replies(engine, tmp_path, monkeypatch, REPLY)
    _posts_for_max(engine, _rate(engine, max_, {"currency": "EUR"}), max_, owner)
    near = _rate(engine, max_, {"currency": "EUR", "rate": "1.13"})
    far = _rate(engine, max_, {"currency": "EUR", "rate": "1.14"})
    assert far["warnings"] == ["The rate is 5.6% above the reference rate of 23 Oct 2026, 1 EUR = 1.08 USD, so "
                               "this card waits for the owner."], far
    _waits_for_owner(engine, far, max_)
    _replies(engine, tmp_path, monkeypatch, {**REPLY, "rates": {"USD": 0.5}})
    _posts_for_max(engine, near, max_, owner)


def test_a_low_rate_then_a_bill_ends_at_the_rate_card(engine):
    """A rule: bills from 1,000.00 wait for the owner. Max types the rate 0.11 to bring a bill of 9,000.00 EUR to
    990.00 USD: the rate card waits for the owner, and his own Yes is refused. His bill at the stored 1.10 is
    9,900.00 USD and waits for the owner too."""
    owner, max_ = _books(engine)
    _yes(engine, owner, door.act(engine, "add_supplier", {"name": "Eurosup", "currency": "EUR"}, owner))
    _yes(engine, owner, door.act(engine, "set_approval_rule", {"document": "record_bill", "from_amount": "1000.00",
                                                               "approver": "owner"}, owner))
    rate = _rate(engine, max_, {"currency": "EUR", "rate": "0.11"})
    _waits_for_owner(engine, rate, max_)
    bill = door.act(engine, "record_bill", {"supplier": "Eurosup", "lines": [{"account": "Rent",
                                                                               "amount": "9000.00"}]}, max_)
    assert bill["kind"] == "card", bill
    needs = _needs(engine, bill)
    assert (needs.get("amount"), needs.get("approvers")) == ("9900.00", [owner["id"]]), needs
    _max_refused(engine, bill, max_)
