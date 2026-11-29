"""With the exchange_rates plugin off, the set_exchange_rate card fetches no reference rate.

The card still appears for an explicit rate, and its Reference row says in one
line that no reference rate is fetched while the plugin is off.
"""
from __future__ import annotations

import json

from erpclaw_core import door, outside, plugins

OFF_LINE = "No reference rate is fetched while the exchange rates plugin is off."


def _write_reply(tmp_path, monkeypatch, name: str, body) -> None:
    folder = tmp_path / "replay" / "api.frankfurter.dev"
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(body) if not isinstance(body, str) else body
    (folder / f"{name}.json").write_text(text, encoding="utf-8")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))


def _rows(out) -> dict:
    return {row["label"]: row["value"] for row in out["rows"]}


def test_plugin_off_card_fetches_nothing(engine, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR", raising=False)

    def fetch(*args, **kwargs):
        raise AssertionError("no fetch with the exchange_rates plugin off")

    monkeypatch.setattr(outside, "get_json", fetch)
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "exchange_rates")
    owner = door.person(engine)
    out = door.act(engine, "set_exchange_rate",
                   {"currency": "EUR", "rate": "1.085", "date": "2026-11-05"}, owner)
    assert out["kind"] == "card", out
    assert _rows(out)["Reference"] == OFF_LINE
    assert "\n" not in _rows(out)["Reference"]
    done = door.approve(engine, out["card_id"], out["digest"], owner)
    assert done["kind"] == "posted", done
    assert done["data"] == {"currency": "EUR", "rate": "1.085", "date": "2026-11-05"}


def test_plugin_on_card_still_fetches_reference(engine, tmp_path, monkeypatch):
    """Control: the interception above is real; with the plugin on the card fetches."""
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    _write_reply(tmp_path, monkeypatch, "EUR-USD-latest",
                 {"base": "EUR", "date": "2026-11-04", "rates": {"USD": 1.0850}})
    real = outside.get_json
    calls: list = []

    def counting(*args, **kwargs):
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(outside, "get_json", counting)
    owner = door.person(engine)
    out = door.act(engine, "set_exchange_rate",
                   {"currency": "EUR", "rate": "1.085", "date": "2026-11-05"}, owner)
    assert out["kind"] == "card", out
    assert calls, "the card should fetch the reference rate with the plugin on"
    assert "Frankfurter" in _rows(out)["Reference"]
