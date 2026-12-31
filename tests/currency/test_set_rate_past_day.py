"""A rate from a past day with no figure sent: the reference of that day, never the newest one.

The outside rate service is never called: its answers are recorded replies. The euro was 1.09 on Friday 30 Oct 2026
(1 Nov is a Sunday) and is 1.25 on the newest day, 18 Dec 2026."""
from __future__ import annotations

import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from conftest import drop_everything, empty_books
from erpclaw_core import db, door, setup
from erpclaw_core.common import company_ctx
from erpclaw_core.plugins import is_enabled
from erpclaw_currency import rates
from erpclaw_sales import tables as t

CUSTOMER = "Rhine Bakery"


def _reply(tmp_path, name, day, rate):
    folder = tmp_path / "replay" / "api.frankfurter.dev"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps({"base": "EUR", "date": day, "rates": {"USD": rate}}))


def _play(eng, owner, action, fields):
    card = door.act(eng, action, fields, owner)
    assert card["kind"] == "card", card
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["kind"] == "posted", done
    return done


@pytest.fixture
def books(monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-20")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    _reply(tmp_path, "EUR-USD-latest", "2026-12-18", 1.25)
    eng = empty_books()
    try:
        setup.create_own_books(eng)
        db.mark_demo(eng, db.EVAL_MARK)
        owner = door.person(eng)
        _play(eng, owner, "set_up_company", {"name": "Rate Day Co", "currency": "USD", "fiscal_year_start_month": 1,
                                             "time_zone": "UTC", "books_start": "2026-01-01"})
        _play(eng, owner, "add_customer", {"name": CUSTOMER})
        _play(eng, owner, "add_item", {"name": "Consulting", "price": "100.00", "kind": "service"})
        with eng.connect() as conn:
            on = is_enabled(conn, "exchange_rates")
        if not on:
            _play(eng, owner, "switch_on_plugin", {"plugin": "exchange_rates"})
        yield eng, owner
    finally:
        drop_everything(eng)
        eng.dispose()


def _rows(card):
    return {row["label"]: row["value"] for row in card["rows"]}


def _invoice_in_dollars(eng, owner):
    done = _play(eng, owner, "create_invoice", {
        "customer": CUSTOMER, "currency": "EUR", "date": "2026-11-05", "submit": True,
        "items": [{"item": "Consulting", "quantity": "1", "rate": "1000.00"}]})
    number = done["data"]["number"]
    with eng.connect() as conn:
        row = conn.execute(select(t.invoice).where(t.invoice.c.number == number)).mappings().one()
    return number, row["functional_total"]


def test_the_rate_from_a_past_day_is_the_rate_of_that_day(books, tmp_path):
    eng, owner = books
    _reply(tmp_path, "EUR-USD-2026-11-01", "2026-10-30", 1.09)
    card = door.act(eng, "set_exchange_rate", {"currency": "EUR", "date": "2026-11-01"}, owner)
    assert card["kind"] == "card", card
    rows = _rows(card)
    assert rows["Rate"] == "1 EUR = 1.09 USD"
    assert rows["From date"] == "1 Nov 2026"
    assert rows["Reference"] == "Reference: 1 EUR = 1.09 USD on 30 Oct 2026 (Frankfurter). Suggested rate: 1.09."
    assert [f["text"] for f in card["filled_in"] if f["field"] == "rate"] == [
        "1.09: you did not send rate, so the Frankfurter reference of 30 Oct 2026 is used."]
    done = door.approve(eng, card["card_id"], card["digest"], owner)
    assert done["data"] == {"currency": "EUR", "rate": "1.09", "date": "2026-11-01"}
    _, dollars = _invoice_in_dollars(eng, owner)
    assert dollars == Decimal("1090.00")


def test_no_rate_for_that_day_asks_for_the_figure(books, tmp_path):
    eng, owner = books
    out = door.act(eng, "set_exchange_rate", {"currency": "EUR", "date": "2026-11-01"}, owner)
    assert (out["kind"], out["code"], out["text"]) == ("refusal", "no_reference_rate", (
        "No rate was sent and Frankfurter published no reference rate for EUR on 1 Nov 2026. "
        "Ask the owner for the rate."))
    # an answer for a later day than the one asked is not the rate of that day
    _reply(tmp_path, "EUR-USD-2026-11-01", "2026-12-18", 1.25)
    out = door.act(eng, "set_exchange_rate", {"currency": "EUR", "date": "2026-11-01"}, owner)
    assert (out["kind"], out["code"]) == ("refusal", "no_reference_rate"), out
    out = door.act(eng, "set_exchange_rate", {"currency": "EUR", "date": "2026-11-01", "rate": "1.09"}, owner)
    assert out["kind"] == "card", out


def test_each_day_keeps_its_own_answer(books, tmp_path):
    eng, _ = books
    _reply(tmp_path, "EUR-USD-2026-11-01", "2026-10-30", 1.09)
    _reply(tmp_path, "EUR-USD-2026-11-02", "2026-11-02", 1.1)
    with eng.connect() as conn:
        ctx = company_ctx(conn)
        from datetime import date
        assert rates._reference(ctx, "EUR", date(2026, 11, 1)) == ("1.09", "1.09", "2026-10-30")
        assert rates._reference(ctx, "EUR", date(2026, 11, 2)) == ("1.1", "1.1", "2026-11-02")
        assert rates._reference(ctx, "EUR") == ("1.25", "1.25", "2026-12-18")
        assert rates._reference(ctx, "EUR", date(2026, 11, 1)) == ("1.09", "1.09", "2026-10-30")


def test_cancel_then_the_same_rate_and_invoice_again(books, tmp_path):
    eng, owner = books
    _reply(tmp_path, "EUR-USD-2026-11-01", "2026-10-30", 1.09)
    _play(eng, owner, "set_exchange_rate", {"currency": "EUR", "date": "2026-11-01"})
    number, dollars = _invoice_in_dollars(eng, owner)
    assert dollars == Decimal("1090.00")
    _play(eng, owner, "cancel_invoice", {"invoice": number})
    done = _play(eng, owner, "set_exchange_rate", {"currency": "EUR", "date": "2026-11-01"})
    assert done["data"] == {"currency": "EUR", "rate": "1.09", "date": "2026-11-01"}
    _, dollars = _invoice_in_dollars(eng, owner)
    assert dollars == Decimal("1090.00")
