"""The reference rate service: the one fetch of a published rate, used by the read tool and the rate card.

The replies are recorded Frankfurter answers: the latest published rate of EUR in USD, 1.08 of 13 Nov 2026,
and the same answer for a date asked after it.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import erpclaw_currency
import erpclaw_exchange_rates.rate as reference
from erpclaw_core import door, outside, plugins
from erpclaw_core.common import Refusal, company_ctx

OFF_LINE = "No reference rate is fetched while the exchange rates plugin is off."
REPLY = {"base": "EUR", "date": "2026-11-13", "rates": {"USD": 1.08}}
SERVICE = "exchange_rates.reference_rate"


def _record_replies(tmp_path, monkeypatch) -> None:
    folder = tmp_path / "replay" / "api.frankfurter.dev"
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("EUR-USD-latest", "EUR-USD-2026-11-15"):
        (folder / f"{name}.json").write_text(json.dumps(REPLY), encoding="utf-8")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))


def _switch(engine, on: bool) -> None:
    """The exchange rates plugin on or off in these books, whichever way new books record it."""
    with engine.begin() as conn:
        enabled = "exchange_rates" in plugins.enabled_plugins(conn)
        if on and not enabled:
            plugins.enable_plugin(conn, "exchange_rates")
        elif enabled and not on:
            plugins.disable_plugin(conn, "exchange_rates")


def _ask(engine, fields: dict) -> dict:
    """The service through the contract, as the currency plugin calls it."""
    with engine.begin() as conn:
        return plugins.call_service(company_ctx(conn), "currency", SERVICE, fields)


def _rows(out) -> dict:
    return {row["label"]: row["value"] for row in out["rows"]}


def test_the_reference_service_answers_and_the_tool_uses_it(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    _record_replies(tmp_path, monkeypatch)
    _switch(engine, True)
    fetched: list[str] = []
    real = outside.get_json

    def counting(plugin, url, *args, **kwargs):
        fetched.append(plugin)
        return real(plugin, url, *args, **kwargs)

    monkeypatch.setattr(outside, "get_json", counting)
    latest = _ask(engine, {"base": "EUR", "quote": "USD"})
    dated = _ask(engine, {"base": "eur", "quote": "usd", "date": "2026-11-15"})
    assert latest == {"rate": "1.08", "date": "2026-11-13", "host": "api.frankfurter.dev"}
    assert dated == latest  # the reply's date wins over the date asked
    assert fetched == ["exchange_rates", "exchange_rates"]

    used: list = []
    one_fetch = reference.reference_rate_fn

    def watched(ctx, inp):
        used.append((inp.base, inp.quote, inp.date))
        return one_fetch(ctx, inp)

    monkeypatch.setattr(reference, "reference_rate_fn", watched)
    owner = door.person(engine)
    out = door.act(engine, "get_exchange_rate", {"base": "EUR", "quote": "USD"}, owner)
    assert out["kind"] == "read", out
    assert (out["data"]["rate"], out["data"]["date"]) == (latest["rate"], latest["date"])
    out = door.act(engine, "get_exchange_rate", {"base": "EUR", "quote": "USD", "date": "2026-11-15"}, owner)
    assert out["kind"] == "read", out
    assert (out["data"]["rate"], out["data"]["date"]) == (dated["rate"], dated["date"])
    assert [u[:2] for u in used] == [("EUR", "USD"), ("EUR", "USD")]
    assert fetched == ["exchange_rates"] * 4  # every fetch in the exchange rates plugin's name

    # one copy of the fetch: the currency plugin names no host and fetches nothing itself
    manifest = plugins.REGISTRY.plugins["currency"].manifest
    assert list(manifest.capabilities.network) == []
    assert f"{SERVICE}?" in manifest.uses
    for source in Path(erpclaw_currency.__file__).parent.rglob("*.py"):
        text = source.read_text(encoding="utf-8")
        assert "frankfurter.dev" not in text, source
        assert "get_json" not in text, source


def test_no_fetch_while_exchange_rates_is_off(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-16")
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR", raising=False)
    _switch(engine, False)
    blocked = [True]
    real = outside.get_json

    def fetch(*args, **kwargs):
        if blocked[0]:
            raise AssertionError("no fetch with the exchange rates plugin off")
        return real(*args, **kwargs)

    monkeypatch.setattr(outside, "get_json", fetch)
    owner = door.person(engine)
    card = {"currency": "EUR", "rate": "1.085", "date": "2026-11-05"}
    out = door.act(engine, "set_exchange_rate", card, owner)
    assert out["kind"] == "card", out
    assert _rows(out)["Reference"] == OFF_LINE

    with pytest.raises(Refusal) as refused:
        _ask(engine, {"base": "EUR", "quote": "USD"})
    assert refused.value.code == "plugin_not_enabled"

    _switch(engine, True)
    _record_replies(tmp_path, monkeypatch)
    blocked[0] = False
    out = door.act(engine, "set_exchange_rate", card, owner)
    assert out["kind"] == "card", out
    assert _rows(out)["Reference"] == ("Reference: 1 EUR = 1.08 USD on 13 Nov 2026 (Frankfurter). "
                                       "Suggested rate: 1.08.")
