"""Due work from the manifests: a planted plugin with one batch kind and one read-only kind.

The daily line names both counts; Prepare makes the batch kind's card only; a skipped day loses nothing;
one failed service leaves the others' line in place.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "books_server"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sales_reminders"))
from test_due_work import _both_due  # noqa: E402
from test_reminders_due import _quiet_seed  # noqa: E402
from test_reminders_plan import _owner  # noqa: E402

import service_plugins as sp  # noqa: E402
import due_work_standin as standin  # noqa: E402
from erpclaw_books_server import due_work  # noqa: E402
from erpclaw_core import door  # noqa: E402
from erpclaw_core.common import Refusal  # noqa: E402
from erpclaw_core.plugins import REGISTRY  # noqa: E402

DAY = "2026-12-04"


def _quiet(engine, monkeypatch):
    owner = _owner(engine)
    _quiet_seed(engine, owner, monkeypatch)
    monkeypatch.setenv("ERPCLAW_TODAY", DAY)
    return owner


def test_declared_services_come_from_the_manifests(engine, monkeypatch):
    sp.install(monkeypatch, engine, standin.tally_plugin())
    assert [name for name, _ in due_work.due_work_services()] == [
        "bank_feeds.due_work", "budgets.due_work", "fixed_assets.due_work", "maintenance.due_work", "payments.due_work", "purchases.due_work",
        "purchases.reorder_due_work", "sales.back_ordered_lines", "sales.due_work",
        "shop_link.due_work", "tally.batch_tally",
        "tally.watch_tally"]


def test_line_names_both_kinds(engine, monkeypatch):
    _quiet(engine, monkeypatch)
    sp.install(monkeypatch, engine, standin.tally_plugin())
    collected = due_work.collect(engine, date(2026, 12, 4))
    assert collected == {
        "total": 5,
        "services": [{"service": "bank_feeds.due_work", "count": 0,
                      "summary": "No bank lines to import."},
                     {"service": "budgets.due_work", "count": 0, "summary": ""},
                     {"service": "fixed_assets.due_work", "count": 0,
                      "summary": "No depreciation is due."},
                     {"service": "maintenance.due_work", "count": 0,
                      "summary": "No preventive service visits due."},
                     {"service": "payments.due_work", "count": 0,
                      "summary": "No payment results to post."},
                     {"service": "purchases.due_work", "count": 0,
                      "summary": "No purchase work is due."},
                     {"service": "purchases.reorder_due_work", "count": 0,
                      "summary": "No items sit at or under their reorder level."},
                     {"service": "sales.back_ordered_lines", "count": 0, "summary": ""},
                     {"service": "sales.due_work", "count": 0,
                      "summary": "No recurring invoices are due."},
                     {"service": "shop_link.due_work", "count": 0,
                      "summary": "No shop orders wait to be posted."},
                     {"service": "tally.batch_tally", "count": 2,
                      "summary": "2 tally jobs are due."},
                     {"service": "tally.watch_tally", "count": 3,
                      "summary": "3 tally watches are due."}]}
    assert due_work.page_line(collected) == "2 tally jobs are due today. 3 tally watches are due today."


def test_prepare_makes_the_batch_kinds_card_only(engine, monkeypatch):
    owner = _quiet(engine, monkeypatch)
    sp.install(monkeypatch, engine, standin.tally_plugin())
    results = due_work.prepare(engine, owner)
    assert set(results) == {"make_tally_jobs"}
    assert results["make_tally_jobs"]["kind"] == "card"


def test_prepare_walks_services_then_batches(engine, monkeypatch):
    owner = _both_due(engine, monkeypatch)
    sp.install(monkeypatch, engine, standin.tally_plugin())
    results = due_work.prepare(engine, owner)
    assert list(results) == ["make_due_invoices", "send_due_reminders", "make_tally_jobs"]
    assert all(result["kind"] == "card" for result in results.values())


def test_skipped_day_loses_nothing(engine, monkeypatch):
    owner = _quiet(engine, monkeypatch)
    sp.install(monkeypatch, engine, standin.tally_plugin())
    first = due_work.collect(engine, date(2026, 12, 4))
    results = due_work.prepare(engine, owner)
    assert set(results) == {"make_tally_jobs"}
    card = results["make_tally_jobs"]
    posted = door.approve(engine, card["card_id"], card["digest"], owner)
    assert posted["kind"] == "posted"
    assert due_work.collect(engine, date(2026, 12, 4)) == first
    assert due_work.collect(engine, date(2026, 12, 5)) == first


def test_collect_leaves_out_one_failed_service(engine, monkeypatch, caplog):
    _quiet(engine, monkeypatch)
    sp.install(monkeypatch, engine, standin.tally_plugin())

    def boom(ctx, inp):
        raise Refusal("the tally store is empty", "tally_empty")

    monkeypatch.setattr(REGISTRY.services["tally.batch_tally"], "fn", boom)
    with caplog.at_level("WARNING", logger="erpclaw_books_server.due_work"):
        collected = due_work.collect(engine, date(2026, 12, 4))
    assert [item["service"] for item in collected["services"]] == [
        "bank_feeds.due_work", "budgets.due_work", "fixed_assets.due_work", "maintenance.due_work", "payments.due_work", "purchases.due_work",
        "purchases.reorder_due_work", "sales.back_ordered_lines", "sales.due_work",
        "shop_link.due_work", "tally.watch_tally"]
    assert collected["total"] == 3
    assert "tally.batch_tally" in caplog.text and "tally_empty" in caplog.text
    assert "the tally store is empty" not in caplog.text
