"""Set an exchange rate through the door, and the two read services."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core.common import Refusal, company_ctx
from erpclaw_core.plugins import REGISTRY, call_service, load_plugins

from erpclaw_currency import tables as t


def _write_reply(tmp_path, monkeypatch, name: str, body) -> None:
    folder = tmp_path / "replay" / "api.frankfurter.dev"
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(body) if not isinstance(body, str) else body
    (folder / f"{name}.json").write_text(text, encoding="utf-8")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))


def _owner(engine):
    return door.person(engine)


def _rows(out) -> dict:
    return {row["label"]: row["value"] for row in out["rows"]}


CONSUMER = "currencytest"


def _consumer(monkeypatch):
    """A caller that declares both currency services, registered for one test."""
    from erpclaw_core.manifest import Capabilities, Manifest, PUBLISHER, Source
    from erpclaw_core.plugins import Plugin
    from service_plugins import register

    manifest = Manifest(name=CONSUMER, version="1.0.0", publisher=PUBLISHER,
                        distribution=f"erpclaw-{CONSUMER}", licence="GPL-3.0-only",
                        source=Source(repository="workspace", commit="workspace"), engine=">=0.0.1",
                        after_core_revision="0004", depends={"currency": ">=0.0.1"}, conflicts=[],
                        owned_tables=[], contracts={}, calls=[], slots={},
                        voucher_types=[], capabilities=Capabilities(network=[], files=[]), metrics=[],
                        uses=["currency.lookup_rate", "currency.convert"])
    register(monkeypatch, Plugin(manifest=manifest, kind="business-module", artifact_digest="0" * 64))
    return CONSUMER


def _lookup(engine, monkeypatch, currency: str, day: str) -> dict:
    caller = _consumer(monkeypatch)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return call_service(ctx, caller, "currency.lookup_rate", {"currency": currency, "date": day})


def _convert(engine, monkeypatch, value: str, from_currency: str, rate: str, to_currency: str) -> dict:
    caller = _consumer(monkeypatch)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return call_service(ctx, caller, "currency.convert",
                            {"amount": {"value": value, "currency": from_currency},
                             "rate": rate, "currency": to_currency})


def test_set_rate_with_reference_then_lookup(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    _write_reply(tmp_path, monkeypatch, "EUR-USD-latest",
                 '{"base": "EUR", "date": "2026-11-04", "rates": {"USD": 1.0850}}')
    owner = _owner(engine)
    out = door.act(engine, "set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": "2026-11-05"}, owner)
    assert out["kind"] == "card", out
    rows = _rows(out)
    assert rows["Currency"] == "EUR"
    assert rows["Rate"] == "1 EUR = 1.085 USD"
    assert rows["From date"] == "5 Nov 2026"
    assert rows["Reference"] == ("Reference: 1 EUR = 1.0850 USD on 4 Nov 2026 (Frankfurter). "
                                 "Suggested rate: 1.085.")
    assert out["books"] == [{"text": "Nothing is posted. New documents use this rate.", "amount": None}]
    assert out["title"] == "Set an exchange rate"
    done = door.approve(engine, out["card_id"], out["digest"], owner)
    assert done["kind"] == "posted", done
    assert done["text"] == "Stored 1 EUR = 1.085 USD from 5 Nov 2026."
    assert done["data"] == {"currency": "EUR", "rate": "1.085", "date": "2026-11-05"}
    assert done["amounts"] == []
    assert done["ledger"] == []
    found = _lookup(engine, monkeypatch, "EUR", "2026-11-06")
    with engine.connect() as conn:
        row_id = conn.execute(select(t.currency_rate.c.id)).scalar_one()
    assert found == {"id": row_id, "rate": "1.085", "rate_date": "2026-11-05"}


def test_second_card_for_same_day_replaces(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    _write_reply(tmp_path, monkeypatch, "EUR-USD-latest",
                 {"base": "EUR", "date": "2026-11-04", "rates": {"USD": 1.085}})
    owner = _owner(engine)
    first = door.act(engine, "set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": "2026-11-05"}, owner)
    assert door.approve(engine, first["card_id"], first["digest"], owner)["kind"] == "posted"
    second = door.act(engine, "set_exchange_rate", {"currency": "EUR", "rate": "1.09", "date": "2026-11-05"}, owner)
    assert second["kind"] == "card", second
    assert door.approve(engine, second["card_id"], second["digest"], owner)["kind"] == "posted"
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        rows = conn.execute(select(t.currency_rate).where(
            t.currency_rate.c.company_id == ctx.company_id, t.currency_rate.c.currency == "EUR")).mappings().all()
        assert len(rows) == 1
        assert format(rows[0]["rate"], "f") == "1.09"
        assert rows[0]["rate_date"].isoformat() == "2026-11-05"
    assert _lookup(engine, monkeypatch, "EUR", "2026-11-06") == {
        "id": rows[0]["id"], "rate": "1.09", "rate_date": "2026-11-05"}


def test_lookup_before_any_row_refuses(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    caller = _consumer(monkeypatch)
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        with pytest.raises(Refusal) as caught:
            call_service(ctx, caller, "currency.lookup_rate", {"currency": "EUR", "date": "2026-11-04"})
    assert caught.value.code == "no_rate"
    assert caught.value.message == "No rate for EUR on 4 Nov 2026."


def test_refusals(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    owner = _owner(engine)
    out = door.act(engine, "set_exchange_rate", {"currency": "XXX", "rate": "1.2", "date": "2026-11-05"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "unknown_currency", "ERPClaw knows no currency XXX.")
    out = door.act(engine, "set_exchange_rate", {"currency": "USD", "rate": "1.2", "date": "2026-11-05"}, owner)
    assert (out["kind"], out["code"], out["text"]) == (
        "refusal", "same_currency", "The books already keep USD; no rate is needed.")
    for bad in ("0", "-1.5", "1.000000001"):
        out = door.act(engine, "set_exchange_rate", {"currency": "EUR", "rate": bad, "date": "2026-11-05"}, owner)
        assert (out["kind"], out["code"], out["text"]) == (
            "refusal", "bad_rate", "A rate is positive with at most 8 decimals."), bad
    out = door.act(engine, "set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": "2026-11-07"}, owner)
    assert (out["kind"], out["code"], out["text"]) == ("refusal", "future_date", "That date is in the future.")


def test_convert_multiplies_and_rounds(engine, monkeypatch):
    out = _convert(engine, monkeypatch, "10.00", "USD", "2", "EUR")
    assert out == {"value": {"value": "20.00", "currency": "EUR"}}


def test_get_exchange_rate_still_answers_with_new_description(engine, tmp_path, monkeypatch):
    load_plugins()
    assert REGISTRY.contracts["get_exchange_rate"].description == (
        "Fetch the reference exchange rate for two currency codes from Frankfurter. "
        "It is not from your books and is never posted.")
    _write_reply(tmp_path, monkeypatch, "EUR-USD-latest",
                 {"base": "EUR", "date": "2026-10-24", "rates": {"USD": 1.08}})
    out = door.act(engine, "get_exchange_rate", {"base": "EUR", "quote": "USD"}, _owner(engine))
    assert out["kind"] == "read"
    assert out["data"] == {"base": "EUR", "quote": "USD", "rate": "1.08", "date": "2026-10-24"}


def test_no_reference_reply_still_stores(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    owner = _owner(engine)
    out = door.act(engine, "set_exchange_rate", {"currency": "EUR", "rate": "1.085", "date": "2026-11-05"}, owner)
    assert out["kind"] == "card", out
    assert _rows(out)["Reference"] == "No reference rate today."
    done = door.approve(engine, out["card_id"], out["digest"], owner)
    assert done["kind"] == "posted", done
    assert done["data"] == {"currency": "EUR", "rate": "1.085", "date": "2026-11-05"}
    with engine.connect() as conn:
        row_id = conn.execute(select(t.currency_rate.c.id)).scalar_one()
    assert _lookup(engine, monkeypatch, "EUR", "2026-11-06") == {
        "id": row_id, "rate": "1.085", "rate_date": "2026-11-05"}


def test_trailing_zeros_normalize_and_eight_places_hold(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    owner = _owner(engine)
    out = door.act(engine, "set_exchange_rate", {"currency": "eur", "rate": "1.10", "date": "2026-11-05"}, owner)
    assert out["kind"] == "card", out
    assert _rows(out)["Rate"] == "1 EUR = 1.1 USD"
    done = door.approve(engine, out["card_id"], out["digest"], owner)
    assert done["data"] == {"currency": "EUR", "rate": "1.1", "date": "2026-11-05"}
    out = door.act(engine, "set_exchange_rate",
                   {"currency": "EUR", "rate": "1.12345678", "date": "2026-11-05"}, owner)
    assert out["kind"] == "card", out
    done = door.approve(engine, out["card_id"], out["digest"], owner)
    assert done["data"]["rate"] == "1.12345678"
    out = door.act(engine, "set_exchange_rate", {"currency": "GBP", "rate": "1.25"}, owner)
    assert out["kind"] == "card", out
    assert _rows(out)["From date"] == "6 Nov 2026"
    assert {"field": "date", "value": "2026-11-06", "why": "today",
            "text": "2026-11-06: you did not send date, so today is used."} in out["filled_in"]
