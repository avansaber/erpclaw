"""A reference rate that changed after the preview gives a fresh card, never a posting at an unseen rate.

Rule 1: the owner approves the rate that the card shows, or sees a fresh card.
`set_exchange_rate` without a rate defaults to the Frankfurter reference.
When the reference moves between the preview and the approval, the approval
must return a fresh card showing the new rate and store nothing; approving
that fresh card then stores the rate the owner saw.
"""
from __future__ import annotations

import json

from sqlalchemy import select

from erpclaw_core import door
from erpclaw_core.common import company_ctx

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


def _stored_rates(engine) -> list:
    with engine.connect() as conn:
        ctx = company_ctx(conn)
        return conn.execute(select(t.currency_rate).where(
            t.currency_rate.c.company_id == ctx.company_id)).mappings().all()


def test_changed_reference_gives_fresh_card_and_second_approval_stores(engine, tmp_path, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-11-06")
    _write_reply(tmp_path, monkeypatch, "EUR-USD-latest",
                 '{"base": "EUR", "date": "2026-11-04", "rates": {"USD": 1.08}}')
    owner = _owner(engine)
    out = door.act(engine, "set_exchange_rate", {"currency": "EUR"}, owner)
    assert out["kind"] == "card", out
    assert _rows(out)["Rate"] == "1 EUR = 1.08 USD"
    # The reference moves before the approval.
    _write_reply(tmp_path, monkeypatch, "EUR-USD-latest",
                 '{"base": "EUR", "date": "2026-11-04", "rates": {"USD": 1.09}}')
    fresh = door.approve(engine, out["card_id"], out["digest"], owner)
    assert fresh["kind"] == "card", fresh
    assert fresh["replaces"] is True
    assert _rows(fresh)["Rate"] == "1 EUR = 1.09 USD"
    rate_entry = [entry for entry in fresh["filled_in"] if entry["field"] == "rate"][0]
    assert rate_entry["value"] == "1.09"
    assert _stored_rates(engine) == []
    done = door.approve(engine, fresh["card_id"], fresh["digest"], owner)
    assert done["kind"] == "posted", done
    assert done["data"] == {"currency": "EUR", "rate": "1.09", "date": "2026-11-06"}
