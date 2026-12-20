"""Approving a set_exchange_rate card posts it, whatever the outside reference does between the card and the Yes.

The card's Reference line is advice: it is fetched once, when the card is made, and read back from that card at the
approval, never fetched again. The card still seals what posts: the currency, the rate, the date and the row it
changes. Through the door on the demo books, two hundred cards, each for its own date (1 Jan 2025 plus one day per
card), each approved once, with the outside door's sender held fixed:

- a steady reply: one card, then "posted", every time;
- a reply that answers the card and then fails, times out, or names a new day and a new rate at the approval: one
  card, then "posted", every time, and the approval sends nothing.

Each posted rate is the card's own, and the books hold one row per date at that rate. A test with no reply of its
own reaches no outside host: the suite closes the outside door's sender.
"""
from __future__ import annotations

import datetime as dt
import json
import urllib.error

import pytest
from sqlalchemy import select

from erpclaw_core import door, outside
from erpclaw_core.common import company_ctx

from erpclaw_currency import tables as t

CARDS = 200
FIRST_DAY = dt.date(2025, 1, 1)
RATE = "0.0066"
CARD_REPLY = {"amount": 1.0, "base": "JPY", "date": "2026-10-23", "rates": {"USD": 0.00655}}
NEW_DAY_REPLY = {"amount": 1.0, "base": "JPY", "date": "2026-10-26", "rates": {"USD": 0.00671}}
REFERENCE = "Reference: 1 JPY = 0.00655 USD on 23 Oct 2026 (Frankfurter). Suggested rate: 0.00655."


class Frankfurter:
    """The outside door's sender, held fixed: `answer` decides each reply; `sent` counts what was sent."""

    def __init__(self):
        self.answer = "card"
        self.sent: list[str] = []

    def __call__(self, url: str, timeout_s: float) -> bytes:
        self.sent.append(url)
        assert url.startswith("https://api.frankfurter.dev/"), url
        if self.answer == "down":
            raise urllib.error.URLError("connection refused")
        if self.answer == "slow":
            raise TimeoutError("timed out")
        return json.dumps(NEW_DAY_REPLY if self.answer == "new day" else CARD_REPLY).encode()


def _rows(out: dict) -> dict:
    return {row["label"]: row["value"] for row in out["rows"]}


def _stored(engine) -> dict:
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        found = conn.execute(select(t.currency_rate.c.rate_date, t.currency_rate.c.rate).where(
            t.currency_rate.c.company_id == ctx.company_id, t.currency_rate.c.currency == "JPY")).all()
    return {day: format(rate.normalize(), "f") for day, rate in found}


@pytest.mark.parametrize("at_approval", ["card", "down", "slow", "new day"])
def test_each_card_posts_at_its_first_yes(engine, monkeypatch, at_approval):
    """The steady reply ("card"), and a reply that changes after the card: it fails ("down"), times out ("slow") or
    names a new day and a new rate ("new day"). Every card posts at its first Yes, at the card's rate.

    First, with no reply of the test's own, the outside door sends nothing (the suite closes it): the card shows the
    fallback line and posts all the same."""
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR", raising=False)
    owner = door.person(engine)
    closed = door.act(engine, "set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": "2025-01-01"}, owner)
    assert closed["kind"] == "card", closed
    assert _rows(closed)["Reference"] == "No reference rate today."
    assert door.approve(engine, closed["card_id"], closed["digest"], owner)["kind"] == "posted"
    frankfurter = Frankfurter()
    monkeypatch.setattr(outside, "_send", frankfurter)
    days = [FIRST_DAY + dt.timedelta(days=i) for i in range(CARDS)]
    for day in days:
        frankfurter.answer = "card"
        fields = {"currency": "JPY", "rate": RATE, "date": day.isoformat()}
        card = door.act(engine, "set_exchange_rate", fields, owner)
        assert card["kind"] == "card", card
        assert _rows(card)["Reference"] == REFERENCE
        assert _rows(card)["Rate"] == f"1 JPY = {RATE} USD"
        frankfurter.answer = at_approval
        sent_before = len(frankfurter.sent)
        done = door.approve(engine, card["card_id"], card["digest"], owner)
        assert done["kind"] == "posted", (day, done)
        assert done["data"] == {"currency": "JPY", "rate": RATE, "date": day.isoformat()}
        if at_approval != "card":
            assert len(frankfurter.sent) == sent_before, "the approval fetched the reference again"
    assert _stored(engine) == {day: RATE for day in days}
