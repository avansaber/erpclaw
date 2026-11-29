"""The kept working set of the loader, with the loader on.

The tests of the keep rule and the file.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import uuid
from datetime import date, timedelta

from mcp import Client

from erpclaw_books_server import kept as kept_mod
from erpclaw_books_server.kept import KEEP_DAYS, KeptSet
from erpclaw_core import db, door
from test_books_server_helpers import Notes, build_open, meta, tool_payload, wait_for

LIST_CHANGED = "notifications/tools/list_changed"
START = date(2026, 11, 2)


class Clock:
    """The date of use, set by the test."""

    def __init__(self, day: date = START):
        self.day = day

    def __call__(self) -> date:
        return self.day


def _list_changed(notes: Notes) -> list:
    return [item for item in notes.items if getattr(item, "method", "") == LIST_CHANGED]


def _books_id(engine) -> str:
    with db.read_only(engine) as conn:
        return db.books_id(conn)


def test_an_area_leaves_after_seven_days_of_use_and_only_in_a_list_request(monkeypatch):
    """On the set itself: days with no use do not count; a
    call of the area's tools keeps it; a leave happens only in ``sweep``."""
    clock = Clock()
    monkeypatch.setattr(kept_mod, "today", clock)
    kept = KeptSet()
    assert kept.load("p", ["invoices", "bank"]) is True
    assert kept.load("p", ["invoices"]) is False
    kept.used("p", "invoices")
    assert KEEP_DAYS == 7
    # Six days of use with gaps of days with no use, and one call of a bank tool.
    for offset in (1, 3, 9, 10, 25, 40):
        clock.day = START + timedelta(days=offset)
        kept.used("p", "bank" if offset == 3 else None)
        assert kept.sweep("p") == []
    assert kept.loaded("p") == {"invoices", "bank"}
    # The seventh day of use: nothing leaves before a list request.
    clock.day = START + timedelta(days=60)
    kept.used("p", None)
    assert kept.loaded("p") == {"invoices", "bank"}
    assert kept.sweep("p") == ["invoices"]
    assert kept.loaded("p") == {"bank"}
    # Bank was called on day 3: days 9, 10, 25, 40, 60 and 61 are six days of
    # use after that call, so it stays; the seventh takes it out.
    clock.day = START + timedelta(days=61)
    kept.used("p", None)
    assert kept.sweep("p") == []
    clock.day = START + timedelta(days=62)
    kept.used("p", None)
    assert kept.sweep("p") == ["bank"]
    assert kept.loaded("p") == set()


def test_start_areas_are_the_first_set_of_each_person(monkeypatch):
    monkeypatch.setattr(kept_mod, "today", Clock())
    kept = KeptSet(start_areas=("invoices", "customers_items"))
    assert kept.loaded("a") == {"invoices", "customers_items"}
    kept.sweep("a")
    assert kept.loaded("b") == {"invoices", "customers_items"}


def test_a_leave_waits_for_the_list_request_and_sends_no_notice(engine, monkeypatch, tmp_path):
    """Through the server: calls on seven days of use leave the
    area in the set; the next list request drops it, with no notice."""
    clock = Clock()
    monkeypatch.setattr(kept_mod, "today", clock)
    path = tmp_path / "kept.json"

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, loader=True, kept_file=path)
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy", message_handler=notes) as client:
            await client.list_tools()
            task = asyncio.ensure_future(client.call_tool(
                "load_tools", {"area": "invoices"}, meta=meta("s-keep")))
            await wait_for(lambda: _list_changed(notes))
            listed = {tool.name for tool in (await client.list_tools()).tools}
            assert tool_payload(await asyncio.wait_for(task, 15))["kind"] == "loaded"
            assert "create_invoice" in listed
            for offset in (1, 2, 5, 9, 12, 13, 20):
                clock.day = START + timedelta(days=offset)
                out = tool_payload(await client.call_tool(
                    "get_metric", {"metric": "receivables"}, meta=meta("s-keep")))
                assert out["kind"] == "read"
            saved = json.loads(path.read_text())
            person = saved["people"][str(owner["id"])]
            assert "invoices" in person["areas"]
            assert len(person["days"]) == 8
            relisted = {tool.name for tool in (await client.list_tools()).tools}
            assert "create_invoice" not in relisted and "load_tools" in relisted
            assert len(_list_changed(notes)) == 1
        saved = json.loads(path.read_text())
        assert "invoices" not in saved["people"][str(owner["id"])]["areas"]

    asyncio.run(scenario())


def test_a_day_with_no_use_does_not_count_through_the_server(engine, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(kept_mod, "today", clock)

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, loader=True, start_areas=("invoices",))
        async with Client(built.mcp_server, mode="legacy") as client:
            assert "create_invoice" in {tool.name for tool in (await client.list_tools()).tools}
            for offset in (30, 60, 90, 120, 150, 180):
                clock.day = START + timedelta(days=offset)
                await client.call_tool("get_metric", {"metric": "receivables"},
                                       meta=meta("s-gaps"))
            clock.day = START + timedelta(days=400)
            listed = {tool.name for tool in (await client.list_tools()).tools}
        assert "create_invoice" in listed

    asyncio.run(scenario())


def test_kept_file_is_written_by_rename_with_mode_0600_and_read_at_start(
        engine, monkeypatch, tmp_path):
    """Written by rename with mode 0600; read at start."""
    path = tmp_path / "state" / "kept.json"
    renames: list[tuple[str, str]] = []
    real_replace = os.replace

    def replace(source, target):
        renames.append((str(source), str(target)))
        return real_replace(source, target)

    monkeypatch.setattr(kept_mod.os, "replace", replace)

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, loader=True, kept_file=path)
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy", message_handler=notes) as client:
            await client.list_tools()
            assert not path.exists()
            task = asyncio.ensure_future(client.call_tool(
                "load_tools", {"area": "invoices"}, meta=meta("s-file")))
            await wait_for(lambda: _list_changed(notes))
            await client.list_tools()
            await asyncio.wait_for(task, 15)
        assert path.exists()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert renames and all(target == str(path) for _source, target in renames)
        assert all(os.path.dirname(source) == str(path.parent) for source, _target in renames)
        assert sorted(item.name for item in path.parent.iterdir()) == ["kept.json"]
        saved = json.loads(path.read_text())
        assert set(saved) == {"books", "people"}
        assert saved["books"] == _books_id(engine)
        person = saved["people"][str(owner["id"])]
        assert set(person) == {"days", "areas"}
        assert set(person["areas"]) == {"invoices"}
        for day in [*person["days"], *person["areas"].values()]:
            date.fromisoformat(day)
        raw = path.read_text()
        for word in ("Stark", "Acme", "owner", "receivables"):
            assert word not in raw

        again = build_open(engine, owner, loader=True, kept_file=path)
        async with Client(again.mcp_server, mode="legacy") as client:
            listed = {tool.name for tool in (await client.list_tools()).tools}
        assert "create_invoice" in listed

    asyncio.run(scenario())


def test_kept_file_of_other_books_or_broken_is_ignored_and_the_server_starts(engine, tmp_path):
    """A file of another books id, and a broken file, are ignored."""
    path = tmp_path / "kept.json"

    async def first_list(built) -> set[str]:
        async with Client(built.mcp_server, mode="legacy") as client:
            return {tool.name for tool in (await client.list_tools()).tools}

    async def scenario():
        owner = door.person(engine)
        today = kept_mod.today().isoformat()
        entry = {"days": [today], "areas": {"invoices": today}}
        path.write_text(json.dumps({"books": str(uuid.uuid4()),
                                    "people": {str(owner["id"]): entry}}))
        assert "create_invoice" not in await first_list(
            build_open(engine, owner, loader=True, kept_file=path))

        path.write_text(json.dumps({"books": _books_id(engine),
                                    "people": {str(owner["id"]): entry}}))
        assert "create_invoice" in await first_list(
            build_open(engine, owner, loader=True, kept_file=path))

        for broken in ("{not json", "[]", json.dumps({"books": _books_id(engine), "people": 3}),
                       json.dumps({"books": _books_id(engine),
                                   "people": {str(owner["id"]): {"days": ["soon"], "areas": {}}}})):
            path.write_text(broken)
            built = build_open(engine, owner, loader=True, kept_file=path)
            listed = await first_list(built)
            assert "create_invoice" not in listed and "load_tools" in listed

        path.write_bytes(b"\xff\xfe\x00")
        built = build_open(engine, owner, loader=True, kept_file=path)
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy", message_handler=notes) as client:
            await client.list_tools()
            task = asyncio.ensure_future(client.call_tool(
                "load_tools", {"area": "bank"}, meta=meta("s-broken")))
            await wait_for(lambda: _list_changed(notes))
            await client.list_tools()
            assert tool_payload(await asyncio.wait_for(task, 15))["kind"] == "loaded"
        saved = json.loads(path.read_text())
        assert saved["books"] == _books_id(engine)
        assert set(saved["people"][str(owner["id"])]["areas"]) == {"bank"}

    asyncio.run(scenario())


def test_without_a_kept_file_nothing_is_written(engine, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    async def scenario():
        owner = door.person(engine)
        built = build_open(engine, owner, loader=True)
        notes = Notes()
        async with Client(built.mcp_server, mode="legacy", message_handler=notes) as client:
            await client.list_tools()
            task = asyncio.ensure_future(client.call_tool(
                "load_tools", {"area": "bank"}, meta=meta("s-memory")))
            await wait_for(lambda: _list_changed(notes))
            await client.list_tools()
            await asyncio.wait_for(task, 15)
        assert list(tmp_path.iterdir()) == []

    asyncio.run(scenario())
