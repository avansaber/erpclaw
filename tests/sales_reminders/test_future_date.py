"""Batch reminders cannot be sent for a future books date."""
import pytest
from sqlalchemy import func, select

from erpclaw_core import door
from erpclaw_core import models as m
from test_reminders_due import _invoice, _outbox
from test_reminders_plan import _owner, _play, _read
from test_reminders_send import _setup


def _ready(engine, monkeypatch):
    owner = _owner(engine)
    _setup(engine, owner, monkeypatch)
    number = _invoice(engine, owner, monkeypatch, "Reminder Test", "2026-11-01")
    return owner, number


def _card_count(engine):
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(m.approval)).scalar_one()


def test_future_send_refused_before_card(engine, monkeypatch):
    owner, _ = _ready(engine, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-04")
    before = _card_count(engine)
    out = door.act(engine, "send_due_reminders", {"date": "2026-12-05"}, owner)
    assert out["kind"] == "refusal"
    assert out["code"] == "future_date"
    assert out["text"] == "Reminders can't be sent for a future date."
    assert _card_count(engine) == before
    assert _outbox(engine) == []


def test_date_now_future_is_refused_at_approval(engine, monkeypatch):
    owner, _ = _ready(engine, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-04")
    card = door.act(engine, "send_due_reminders", {"date": "2026-12-04"}, owner)
    assert card["kind"] == "card", card
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-03")
    out = door.approve(engine, card["card_id"], card["digest"], owner)
    assert out["kind"] == "refusal", out
    assert out["code"] == "future_date"
    assert out["text"].endswith("Reminders can't be sent for a future date.")
    assert _outbox(engine) == []


@pytest.mark.parametrize("day", ["2026-12-04", "2026-12-05"])
def test_send_today_or_past(engine, monkeypatch, day):
    owner, number = _ready(engine, monkeypatch)
    _, out = _play(engine, owner, "send_due_reminders", {"date": "2026-12-04"}, monkeypatch, day)
    assert [r["invoice"] for r in out["data"]["reminders"]] == [number]
    assert len(_outbox(engine)) == 1


def test_list_future_reminders_is_still_a_read(engine, monkeypatch):
    owner, number = _ready(engine, monkeypatch)
    out = _read(engine, owner, "list_due_reminders", {"date": "2026-12-04"}, monkeypatch, "2026-12-03")
    assert [r["invoice"] for r in out["data"]["rows"]] == [number]
    assert _outbox(engine) == []
