"""The company's calendar day of a Unix moment.

A provider's stamp is dated by the company's time zone, never the
machine's: the same moment can be another day elsewhere. Made-up books
only, through the test support's helpers.
"""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from conftest import drop_everything, empty_books
from erpclaw_core import setup
from erpclaw_core.common import company_ctx
from erpclaw_core.dates import day_of_timestamp


@pytest.fixture
def auckland_books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Harbour Co", time_zone="Pacific/Auckland")
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


@pytest.fixture
def utc_books():
    eng = empty_books()
    try:
        setup.create_company(eng, "Meridian Co")
        yield eng
    finally:
        drop_everything(eng)
        eng.dispose()


def _day(eng, unix_seconds):
    with eng.connect() as conn:
        return day_of_timestamp(company_ctx(conn), unix_seconds)


def test_company_zone_wins_over_utc(auckland_books):
    # 2026-11-15 12:00 UTC is 2026-11-16 01:00 in Auckland (daylight time).
    noon_utc = datetime(2026, 11, 15, 12, 0, tzinfo=ZoneInfo("UTC")).timestamp()
    assert _day(auckland_books, noon_utc) == date(2026, 11, 16)


def test_a_moment_at_midnight_in_the_company_zone(auckland_books):
    midnight = datetime(2026, 11, 16, 0, 0, tzinfo=ZoneInfo("Pacific/Auckland")).timestamp()
    assert _day(auckland_books, midnight) == date(2026, 11, 16)
    assert _day(auckland_books, midnight - 1) == date(2026, 11, 15)
    assert _day(auckland_books, int(midnight)) == date(2026, 11, 16)


def test_utc_company_reads_the_utc_day(utc_books):
    moment = datetime(2026, 11, 15, 23, 30, tzinfo=ZoneInfo("UTC")).timestamp()
    assert _day(utc_books, moment) == date(2026, 11, 15)


def test_a_pinned_test_today_does_not_move_a_fixed_moment(auckland_books, monkeypatch):
    monkeypatch.setenv("ERPCLAW_TODAY", "2026-01-02")
    noon_utc = datetime(2026, 11, 15, 12, 0, tzinfo=ZoneInfo("UTC")).timestamp()
    assert _day(auckland_books, noon_utc) == date(2026, 11, 16)


def test_no_zone_on_the_context_reads_utc(utc_books):
    moment = datetime(2026, 11, 15, 23, 30, tzinfo=ZoneInfo("UTC")).timestamp()
    with utc_books.connect() as conn:
        ctx = company_ctx(conn)
        ctx.extra = {}
        assert day_of_timestamp(ctx, moment) == date(2026, 11, 15)
