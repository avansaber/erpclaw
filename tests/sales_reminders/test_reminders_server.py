"""The new actions through the tool server and the chat way, plus the timer read."""
from __future__ import annotations

import asyncio
import importlib.util
from datetime import date as _date
from pathlib import Path

from mcp import Client

from erpclaw_core import door
from erpclaw_core.common import company_ctx
from erpclaw_core.db import read_only
from erpclaw_core.plugins import REGISTRY
from test_reminders_due import _quiet_seed
from test_reminders_plan import _owner, _play

_HELPERS = Path(__file__).resolve().parents[1] / "books_server" / "test_books_server_helpers.py"
_spec = importlib.util.spec_from_file_location("bs_helpers", _HELPERS)
_bs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bs)
build_open, meta, tool_payload = _bs.build_open, _bs.meta, _bs.tool_payload


def test_due_read_over_mcp(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-11-01")
    _play(engine, owner, "create_invoice",
          {"customer": "Reminder Test", "items": [{"item": "Copper Wire", "quantity": "2"}]},
          monkeypatch, "2026-11-01")
    _play(engine, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch, "2026-11-01")

    async def scenario():
        built = build_open(engine, owner)
        async with Client(built.mcp_server, mode="legacy") as client:
            result = await client.call_tool("list_due_reminders", {"date": "2026-12-04"},
                                            meta=meta("s-rem"))
        return tool_payload(result)

    payload = asyncio.run(scenario())
    assert payload["kind"] == "read" and payload["action"] == "list_due_reminders"
    assert payload["data"]["count"] == 1


def test_chat_way_sees_reminder_tools(engine):
    owner = _owner(engine)
    names = {t["function"]["name"] for t in door.tools(engine, owner)}
    for action in ("set_reminder_plan", "stop_reminders", "resume_reminders",
                   "list_due_reminders", "send_due_reminders", "send_payment_reminder"):
        assert action in names, action
    schemas = {t["function"]["name"]: t["function"]["parameters"] for t in door.tools(engine, owner)}
    # A field the owner did not say is left out
    assert "Leave out" in str(schemas["set_reminder_plan"])
    assert "Leave out" in str(schemas["send_due_reminders"])


def test_due_work_covers_reminders(engine, monkeypatch):
    from erpclaw_sales.recurring import DueWorkIn

    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-11-01")
    _play(engine, owner, "create_invoice",
          {"customer": "Reminder Test", "items": [{"item": "Copper Wire", "quantity": "2"}]},
          monkeypatch, "2026-11-01")
    _play(engine, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch, "2026-11-01")
    assert "sales.due_work" in REGISTRY.services
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-04")
    with read_only(engine) as conn:
        ctx = company_ctx(conn)
        out = REGISTRY.services["sales.due_work"].fn(ctx, DueWorkIn(date=_date(2026, 12, 4)))
    assert out == {"count": 1, "summary": "1 payment reminder is due."}
    with read_only(engine) as conn:
        ctx = company_ctx(conn)
        out = REGISTRY.services["sales.due_work"].fn(ctx, DueWorkIn(date=_date(2026, 12, 3)))
    assert out == {"count": 0, "summary": "No recurring invoices are due."}


def test_due_work_combines_both_kinds(engine, monkeypatch):
    from erpclaw_sales.recurring import DueWorkIn

    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    _play(engine, owner, "add_customer", {"name": "Reminder Test", "email": "pay@test.example"},
          monkeypatch, "2026-11-01")
    _play(engine, owner, "create_invoice",
          {"customer": "Reminder Test", "items": [{"item": "Copper Wire", "quantity": "2"}]},
          monkeypatch, "2026-11-01")
    _play(engine, owner, "set_reminder_plan", {"steps": [3, 7, 14]}, monkeypatch, "2026-11-01")
    _play(engine, owner, "create_recurring_invoice",
          {"customer": "Reminder Test", "items": [{"item": "Copper Wire", "quantity": "1"}],
           "unit": "month", "start_date": "2026-10-01"}, monkeypatch, "2026-11-01")
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-12-04")
    with read_only(engine) as conn:
        ctx = company_ctx(conn)
        out = REGISTRY.services["sales.due_work"].fn(ctx, DueWorkIn(date=_date(2026, 12, 4)))
    # 3 recurring runs (Oct, Nov, Dec) and 1 reminder
    assert out == {"count": 4, "summary": "3 recurring invoices and 1 payment reminder are due."}
