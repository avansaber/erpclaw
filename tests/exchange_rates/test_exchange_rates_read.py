"""The exchange rates plugin through the door: load, switch-on, reads, refusals, no writes."""
from __future__ import annotations

import json
import urllib.parse
from importlib import metadata

from erpclaw_core import door, outside, plugins
from erpclaw_core.plugins import REGISTRY

from bookdiff import assert_changes, snapshot


def _write_reply(tmp_path, monkeypatch, name: str, body) -> None:
    folder = tmp_path / "replay" / "api.frankfurter.dev"
    folder.mkdir(parents=True, exist_ok=True)
    text = json.dumps(body) if not isinstance(body, str) else body
    (folder / f"{name}.json").write_text(text, encoding="utf-8")
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))


def _owner(engine):
    return door.person(engine)


def _walk_no_float(node) -> None:
    assert not isinstance(node, float), f"float found: {node!r}"
    if isinstance(node, dict):
        for value in node.values():
            _walk_no_float(value)
    elif isinstance(node, (list, tuple)):
        for value in node:
            _walk_no_float(value)


def test_engine_loads_plugin_with_one_host():
    plugins.load_plugins()
    plugin = REGISTRY.plugins["exchange_rates"]
    assert plugin.manifest.name == "exchange_rates"
    assert plugin.manifest.distribution == "erpclaw-exchange-rates"
    assert plugin.manifest.version == "0.0.1"
    assert list(plugin.manifest.capabilities.network) == ["api.frankfurter.dev"]
    assert plugin.manifest.contracts == {"get_exchange_rate": "read"}
    assert [c.name for c in plugin.contracts] == ["get_exchange_rate"]
    entries = [ep for ep in metadata.entry_points(group="erpclaw.plugins") if ep.name == "exchange_rates"]
    assert len(entries) == 1


def test_off_plugin_answers_switch_on_and_hides_tool(engine):
    with engine.begin() as conn:
        plugins.disable_plugin(conn, "exchange_rates")
    owner = _owner(engine)
    out = door.act(engine, "get_exchange_rate", {"base": "EUR", "quote": "USD"}, owner)
    assert out["kind"] == "switch_on"
    assert out["action"] == "get_exchange_rate"
    assert out["plugin"] == "exchange_rates"
    assert out["next_action"] == "switch_on_plugin"
    assert out["next_fields"] == {"plugin": "exchange_rates"}
    names = [item["function"]["name"] for item in door.tools(engine, owner)]
    assert "get_exchange_rate" not in names
    assert "switch_on_plugin" in names


def test_on_plugin_offers_tool(engine):
    owner = _owner(engine)
    names = [item["function"]["name"] for item in door.tools(engine, owner)]
    assert "get_exchange_rate" in names


def test_read_with_recorded_reply(engine, tmp_path, monkeypatch):
    _write_reply(tmp_path, monkeypatch, "EUR-USD-latest",
                 {"base": "EUR", "date": "2026-10-24", "rates": {"USD": 1.08}})
    owner = _owner(engine)
    out = door.act(engine, "get_exchange_rate", {"base": "EUR", "quote": "USD"}, owner)
    assert out["kind"] == "read"
    assert out["action"] == "get_exchange_rate"
    assert out["fields"] == {"base": "EUR", "quote": "USD"}
    assert out["data"] == {"base": "EUR", "quote": "USD", "rate": "1.08", "date": "2026-10-24"}
    assert out["amounts"] == []
    assert out["source"] == {"name": "Frankfurter", "host": "api.frankfurter.dev",
                             "as_of": "2026-10-24"}
    assert "Frankfurter" in out["text"]
    assert "not from your books" in out["text"]
    assert "1.08" in out["text"]


def test_rate_is_exact_text_with_no_float_anywhere(engine, tmp_path, monkeypatch):
    _write_reply(tmp_path, monkeypatch, "EUR-USD-latest",
                 {"base": "EUR", "date": "2026-10-24", "rates": {"USD": 1.08}})
    out = door.act(engine, "get_exchange_rate", {"base": "EUR", "quote": "USD"}, _owner(engine))
    assert out["kind"] == "read"
    assert out["data"]["rate"] == "1.08"
    assert isinstance(out["data"]["rate"], str)
    _walk_no_float(out)


def test_with_date_reads_dated_file(engine, tmp_path, monkeypatch):
    _write_reply(tmp_path, monkeypatch, "EUR-USD-2026-10-24",
                 {"base": "EUR", "date": "2026-10-24", "rates": {"USD": 1.07}})
    owner = _owner(engine)
    out = door.act(engine, "get_exchange_rate",
                   {"base": "EUR", "quote": "USD", "date": "2026-10-24"}, owner)
    assert out["kind"] == "read"
    assert out["data"] == {"base": "EUR", "quote": "USD", "rate": "1.07", "date": "2026-10-24"}
    assert out["source"]["as_of"] == "2026-10-24"


def test_with_date_hits_dated_address(engine, monkeypatch):
    monkeypatch.delenv("ERPCLAW_OUTSIDE_REPLAY_DIR", raising=False)
    calls: list[str] = []

    def fake(url: str, timeout_s: float) -> bytes:
        calls.append(url)
        return b'{"base": "EUR", "date": "2026-10-24", "rates": {"USD": 1.07}}'

    monkeypatch.setattr(outside, "_send", fake)
    out = door.act(engine, "get_exchange_rate",
                   {"base": "EUR", "quote": "USD", "date": "2026-10-24"}, _owner(engine))
    assert out["kind"] == "read"
    assert len(calls) == 1
    parts = urllib.parse.urlsplit(calls[0])
    assert parts.path.endswith("/v1/2026-10-24")
    assert dict(urllib.parse.parse_qsl(parts.query)) == {"base": "EUR", "symbols": "USD"}


def test_reply_date_wins_over_asked_date(engine, tmp_path, monkeypatch):
    _write_reply(tmp_path, monkeypatch, "EUR-USD-2026-10-25",
                 {"base": "EUR", "date": "2026-10-24", "rates": {"USD": 1.07}})
    out = door.act(engine, "get_exchange_rate",
                   {"base": "EUR", "quote": "USD", "date": "2026-10-25"}, _owner(engine))
    assert out["kind"] == "read"
    assert out["data"]["date"] == "2026-10-24"
    assert out["source"]["as_of"] == "2026-10-24"


def test_lower_case_codes_are_stored_in_capitals(engine, tmp_path, monkeypatch):
    _write_reply(tmp_path, monkeypatch, "EUR-USD-latest",
                 {"base": "EUR", "date": "2026-10-24", "rates": {"USD": 1.08}})
    out = door.act(engine, "get_exchange_rate", {"base": "eur", "quote": "usd"}, _owner(engine))
    assert out["kind"] == "read"
    assert out["data"]["base"] == "EUR"
    assert out["data"]["quote"] == "USD"


def test_code_that_is_not_three_letters_is_invalid(engine):
    out = door.act(engine, "get_exchange_rate", {"base": "EU", "quote": "USD"}, _owner(engine))
    assert out["kind"] == "refusal"
    assert out["code"] == "invalid_field"


def _assert_one_plain_sentence(out, code: str) -> None:
    assert out["kind"] == "refusal", out
    assert out["code"] == code, out
    text = out["text"]
    assert isinstance(text, str) and text.strip().endswith(".")
    assert text.count(".") == 1, text
    assert not any(ch.isdigit() for ch in text), text
    assert out.get("amounts", []) == []


def test_equal_codes_refused_in_one_sentence(engine, tmp_path, monkeypatch):
    _write_reply(tmp_path, monkeypatch, "EUR-EUR-latest",
                 {"base": "EUR", "date": "2026-10-24", "rates": {"EUR": 1}})
    out = door.act(engine, "get_exchange_rate", {"base": "EUR", "quote": "EUR"}, _owner(engine))
    _assert_one_plain_sentence(out, "same_currency")
    out = door.act(engine, "get_exchange_rate", {"base": "eur", "quote": "EUR"}, _owner(engine))
    _assert_one_plain_sentence(out, "same_currency")


def test_future_date_refused(engine):
    out = door.act(engine, "get_exchange_rate",
                   {"base": "EUR", "quote": "USD", "date": "2026-10-27"}, _owner(engine))
    _assert_one_plain_sentence(out, "future_date")


def test_reply_without_rate_refused(engine, tmp_path, monkeypatch):
    _write_reply(tmp_path, monkeypatch, "EUR-GBP-latest",
                 {"base": "EUR", "date": "2026-10-24", "rates": {}})
    out = door.act(engine, "get_exchange_rate", {"base": "EUR", "quote": "GBP"}, _owner(engine))
    _assert_one_plain_sentence(out, "rate_not_published")


def test_missing_recorded_file_passes_through(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_OUTSIDE_REPLAY_DIR", str(tmp_path / "replay"))
    out = door.act(engine, "get_exchange_rate", {"base": "EUR", "quote": "USD"}, _owner(engine))
    assert out["kind"] == "refusal"
    assert out["code"] == "outside_unavailable"


def test_read_writes_nothing(engine, tmp_path, monkeypatch):
    _write_reply(tmp_path, monkeypatch, "EUR-USD-latest",
                 {"base": "EUR", "date": "2026-10-24", "rates": {"USD": 1.08}})
    before = snapshot(engine)
    out = door.act(engine, "get_exchange_rate", {"base": "EUR", "quote": "USD"}, _owner(engine))
    assert out["kind"] == "read"
    assert_changes(before, snapshot(engine), {})
