"""The dated currency lookup names the same row it reads."""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core.common import Refusal, company_ctx, new_id
from erpclaw_currency.tables import currency_rate

from test_exchange_rates import _lookup, _write_reply


def test_lookup_rate_names_the_selected_row_and_accepts_spaced_codes(base_books, monkeypatch, tmp_path):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    _write_reply(tmp_path, monkeypatch, "EUR-USD-latest",
                 '{"base": "EUR", "date": "2026-11-13", "rates": {"USD": 1.0850}}')
    owner = door.person(base_books)
    dated = {"2026-11-05": "1.085", "2026-11-10": "1.09"}
    for day, rate in dated.items():
        card = door.act(base_books, "set_exchange_rate", {"currency": "EUR", "rate": rate, "date": day}, owner)
        assert card["kind"] == "card", card
        assert door.approve(base_books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    with base_books.connect() as conn:
        ctx = company_ctx(conn)
        ids = {day.isoformat(): row_id for day, row_id in conn.execute(
            select(currency_rate.c.rate_date, currency_rate.c.id).where(
                currency_rate.c.company_id == ctx.company_id, currency_rate.c.currency == "EUR"))}
    assert _lookup(base_books, monkeypatch, "EUR", "2026-11-09") == {
        "id": ids["2026-11-05"], "rate": "1.085", "rate_date": "2026-11-05"}
    assert _lookup(base_books, monkeypatch, " eur ", "2026-11-10") == {
        "id": ids["2026-11-10"], "rate": "1.09", "rate_date": "2026-11-10"}

    card = door.act(base_books, "set_exchange_rate",
                    {"currency": " eur ", "rate": "1.100", "date": "2026-11-10"}, owner)
    assert card["kind"] == "card", card
    assert door.approve(base_books, card["card_id"], card["digest"], owner)["kind"] == "posted"
    assert _lookup(base_books, monkeypatch, "EUR", "2026-11-15") == {
        "id": ids["2026-11-10"], "rate": "1.1", "rate_date": "2026-11-10"}
    out = door.act(base_books, "get_exchange_rate", {"base": " eur ", "quote": " usd "}, owner)
    assert out["kind"] == "read", out
    assert out["data"] == {"base": "EUR", "quote": "USD", "date": "2026-11-13", "rate": "1.0850"}
    assert "Reference rate of 13 Nov 2026" in out["text"]

    with base_books.begin() as conn:
        ctx = company_ctx(conn)
        conn.execute(currency_rate.insert().values(
            id=new_id(), company_id=ctx.company_id, currency="EUR", rate_date=date(2026, 11, 15), rate="1" + "0" * 30))
    for code, day, refusal, words in (
        ("EUR", "2026-11-04", "no_rate", "No rate for EUR on 4 Nov 2026."),
        ("ZZZ", "2026-11-10", "unknown_currency", "ERPClaw knows no currency ZZZ."),
        ("EUR", "2026-11-15", "rate_too_large",
         "The rate stored for EUR from 15 Nov 2026 has more than 15 digits before the decimal point. Set a new rate."),
    ):
        with pytest.raises(Refusal) as caught:
            _lookup(base_books, monkeypatch, code, day)
        assert (caught.value.code, caught.value.message) == (refusal, words)
