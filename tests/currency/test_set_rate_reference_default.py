"""set_exchange_rate without a rate defaults to the reference rate (rule 8).

On main, rate is required, so a call without a rate is refused invalid_field
and the model must guess a rate. After the fix, with no rate the reference
rate is the default (in filled_in, card names source and date). With no rate
and no reference (plugin off, or service has none), it refuses asking for the
owner's rate (or the plugin).
"""
from __future__ import annotations

import json

from erpclaw_core import door, plugins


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


def test_missing_rate_uses_reference_as_default(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    _write_reply(tmp_path, monkeypatch, "EUR-USD-latest",
                 '{"base": "EUR", "date": "2026-11-04", "rates": {"USD": 1.0850}}')
    owner = _owner(engine)
    out = door.act(engine, "set_exchange_rate", {"currency": "EUR"}, owner)
    assert out["kind"] == "card", out
    rows = _rows(out)
    assert rows["Rate"] == "1 EUR = 1.085 USD"
    assert rows["Reference"] == ("Reference: 1 EUR = 1.0850 USD on 4 Nov 2026 (Frankfurter). "
                                 "Suggested rate: 1.085.")
    assert rows["From date"] == "6 Nov 2026"
    filled = {(entry["field"], entry["value"]) for entry in out["filled_in"]}
    assert ("rate", "1.085") in filled
    assert ("date", "2026-11-06") in filled
    rate_entry = [entry for entry in out["filled_in"] if entry["field"] == "rate"][0]
    assert "Frankfurter" in rate_entry["text"]
    assert "4 Nov 2026" in rate_entry["text"]
    done = door.approve(engine, out["card_id"], out["digest"], owner)
    assert done["kind"] == "posted", done
    assert done["data"] == {"currency": "EUR", "rate": "1.085", "date": "2026-11-06"}


def test_missing_rate_plugin_off_refuses_with_switch_on(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    # A reference reply exists, but the plugin is off: still no default.
    _write_reply(tmp_path, monkeypatch, "EUR-USD-latest",
                 {"base": "EUR", "date": "2026-11-04", "rates": {"USD": 1.0850}})
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "exchange_rates")
    owner = _owner(engine)
    out = door.act(engine, "set_exchange_rate", {"currency": "EUR"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "no_reference_rate"
    assert "exchange rates plugin" in out["text"].lower() or "exchange rates" in out["text"]
    assert "owner" in out["text"].lower() or "ask" in out["text"].lower()
    assert out["next_action"] == "switch_on_plugin"
    # An explicit rate still stores when the plugin is off (seeds rely on it).
    out = door.act(engine, "set_exchange_rate",
                   {"currency": "EUR", "rate": "1.08", "date": "2026-11-05"}, owner)
    assert out["kind"] == "card", out


def test_missing_rate_no_reference_refuses_asking_owner(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    owner = _owner(engine)
    out = door.act(engine, "set_exchange_rate", {"currency": "EUR"}, owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "no_reference_rate"
    assert "owner" in out["text"].lower() or "ask" in out["text"].lower()
    assert out.get("next_action") is None
